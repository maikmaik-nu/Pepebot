import os, time, math, hmac, hashlib, threading, requests, json
from flask import Flask, request, jsonify

app = Flask(__name__)
API_KEY = os.getenv("BYBIT_API_KEY", "")
API_SECRET = os.getenv("BYBIT_API_SECRET", "")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "pepe123")
BASE_URL = "https://api.bybit.eu"
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
RECV_WINDOW = "5000"
check_lock = threading.Lock()
STATE = {"PEPEUSDC": None, "XRPUSDT": None}

def log(m):
    print(m, flush=True)

def sign_get(params, t):
    q = "&".join(f"{k}={v}" for k, v in sorted(params.items()))
    payload = f"{t}{API_KEY}{RECV_WINDOW}{q}"
    return hmac.new(API_SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()

def sign_post(body_str, t):
    payload = f"{t}{API_KEY}{RECV_WINDOW}{body_str}"
    return hmac.new(API_SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()

def get(path, params={}):
    t = str(int(time.time() * 1000))
    h = {"X-BAPI-API-KEY": API_KEY, "X-BAPI-SIGN": sign_get(params, t), "X-BAPI-TIMESTAMP": t, "X-BAPI-RECV-WINDOW": RECV_WINDOW}
    return requests.get(BASE_URL + path, params=params, headers=h, timeout=10).json()

def post(path, body={}):
    t = str(int(time.time() * 1000))
    body_str = json.dumps(body, separators=(',', ':')) if body else ""
    h = {"X-BAPI-API-KEY": API_KEY, "X-BAPI-SIGN": sign_post(body_str, t), "X-BAPI-TIMESTAMP": t, "X-BAPI-RECV-WINDOW": RECV_WINDOW, "Content-Type": "application/json"}
    return requests.post(BASE_URL + path, data=body_str, headers=h, timeout=10).json()

def tg(m):
    if TELEGRAM_TOKEN and TELEGRAM_CHAT_ID:
        try: requests.post(f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage", json={"chat_id": TELEGRAM_CHAT_ID, "text": m}, timeout=10)
        except: pass

def balance():
    try:
        d = get("/v5/account/wallet-balance", {"accountType": "UNIFIED"})
        coins = d.get("result", {}).get("list", [{}])[0].get("coin", [])
        return {c["coin"]: float(c.get("walletBalance", 0) or 0) for c in coins}
    except Exception as e:
        log(f"BALANCE FAIL {e}")
        return {"USDC": 0, "PEPE": 0, "USDT": 0, "XRP": 0}

def get_price(symbol):
    d = get("/v5/market/tickers", {"category": "spot", "symbol": symbol})
    try:
        return float(d["result"]["list"][0]["lastPrice"])
    except:
        return 0

def place_buy(symbol, amount_quote):
    # FIX: Bybit wil qty in BASE coin, niet in USDT/USDC
    # Dus reken we zelf om: qty = quote / prijs
    if amount_quote < 5:
        return {}
    price = get_price(symbol)
    if price <= 0:
        log(f"BUY FAIL geen prijs voor {symbol}")
        return {}

    # PEPE heeft step 1000, XRP step 0.1
    step = 1000 if symbol == "PEPEUSDC" else 0.1
    total_base = math.floor((amount_quote / price) / step) * step
    if total_base <= 0:
        return {}

    done, res = 0, {}
    # In chunks kopen om slippage te beperken
    chunk = 2500000 if symbol == "PEPEUSDC" else 100
    while done < total_base:
        q = math.floor(min(chunk, total_base - done) / step) * step
        if q <= 0: break
        res = post("/v5/order/create", {"category": "spot", "symbol": symbol, "side": "Buy", "orderType": "Market", "qty": str(int(q) if step >= 1 else q)})
        log(f"ORDER Buy {q} {done+q}/{total_base} -> {res}")
        if res.get("retCode") != 0: break
        done += q
        time.sleep(0.5)
    return res

def place_sell(symbol, amount_base):
    step = 1000 if symbol == "PEPEUSDC" else 0.1
    chunk = 2500000 if symbol == "PEPEUSDC" else 100
    total = math.floor(amount_base / step) * step
    if total <= 0: return {}
    done, res = 0, {}
    while done < total:
        q = math.floor(min(chunk, total - done) / step) * step
        if q <= 0: break
        res = post("/v5/order/create", {"category": "spot", "symbol": symbol, "side": "Sell", "orderType": "Market", "qty": str(int(q) if step >= 1 else q)})
        log(f"ORDER Sell {q} {done+q}/{total} -> {res}")
        if res.get("retCode") != 0: break
        done += q
        time.sleep(0.5)
    return res

def handle_tv_signal(symbol, action):
    if not check_lock.acquire(blocking=False):
        log("TV signaal genegeerd, bezig")
        return
    try:
        b = balance()
        log(f"TV {symbol} {action} BAL: USDT={b.get('USDT',0)} USDC={b.get('USDC',0)} PEPE={b.get('PEPE',0)} XRP={b.get('XRP',0)}")
        quote, base = ("USDC", "PEPE") if symbol == "PEPEUSDC" else ("USDT", "XRP")

        if action == "BUY" and STATE[symbol] != "BUY":
            amt = b.get(quote, 0)
            if amt >= 5:
                r = place_buy(symbol, amt)
                if r.get("retCode") == 0:
                    STATE[symbol] = "BUY"
                    tg(f"{symbol} GEKOCHT via TradingView voor {amt} {quote}")
        elif action == "SELL" and STATE[symbol] != "SELL":
            amt = b.get(base, 0)
            min_amt = 1000 if symbol == "PEPEUSDC" else 1
            if amt >= min_amt:
                r = place_sell(symbol, amt)
                if r.get("retCode") == 0:
                    STATE[symbol] = "SELL"
