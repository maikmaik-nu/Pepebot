import os, time, math, hmac, hashlib, threading, requests, json, re
from flask import Flask, request, jsonify

app = Flask(__name__)

API_KEY = os.getenv("BYBIT_API_KEY", "")
API_SECRET = os.getenv("BYBIT_API_SECRET", "")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "pepe123")
BASE_URL = "https://api.bybit.eu"
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

RECV_WINDOW = "5000"
CHUNK_USDC = 10
CHUNK_USDT = 10
CHUNK_PEPE = 2500000
CHUNK_XRP = 100
check_lock = threading.Lock()

state = {
    "PEPEUSDC": {"trend": None, "trailing": None},
    "XRPUSDT": {"trend": None, "trailing": None},
}

def log(m):
    print(m, flush=True)

def sign_get(params, t):
    q = "&".join(f"{k}={v}" for k, v in sorted(params.items()))
    payload = f"{t}{API_KEY}{RECV_WINDOW}{q}"
    return hmac.new(API_SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()

def sign_post(body_str, t):
    payload = f"{t}{API_KEY}{RECV_WINDOW}{body_str}"
    return hmac.new(API_SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()

def get_public(path, params={}):
    try:
        return requests.get(BASE_URL + path, params=params, timeout=10).json()
    except Exception as e:
        log(f"PUBLIC GET FAIL {path} {e}")
        return {}

def get(path, params={}):
    t = str(int(time.time() * 1000))
    h = {"X-BAPI-API-KEY": API_KEY, "X-BAPI-SIGN": sign_get(params, t), "X-BAPI-TIMESTAMP": t, "X-BAPI-RECV-WINDOW": RECV_WINDOW}
    try:
        return requests.get(BASE_URL + path, params=params, headers=h, timeout=10).json()
    except Exception as e:
        log(f"GET FAIL {path} {e}")
        return {}

def post(path, body={}):
    t = str(int(time.time() * 1000))
    body_str = json.dumps(body, separators=(',', ':')) if body else ""
    h = {"X-BAPI-API-KEY": API_KEY, "X-BAPI-SIGN": sign_post(body_str, t), "X-BAPI-TIMESTAMP": t, "X-BAPI-RECV-WINDOW": RECV_WINDOW, "Content-Type": "application/json"}
    try:
        return requests.post(BASE_URL + path, data=body_str, headers=h, timeout=10).json()
    except Exception as e:
        log(f"POST FAIL {path} {e}")
        return {"retCode": -1, "retMsg": str(e)}

def tg(m):
    log(f"TG: {m}")
    if TELEGRAM_TOKEN and TELEGRAM_CHAT_ID:
        try:
            requests.post(f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage", json={"chat_id": TELEGRAM_CHAT_ID, "text": m}, timeout=10)
        except Exception:
            pass

def balance():
    b = {"USDC": 0, "PEPE": 0, "USDT": 0, "XRP": 0}
    for acct in ["SPOT", "UNIFIED"]:
        try:
            d = get("/v5/account/wallet-balance", {"accountType": acct})
            lists = d.get("result", {}).get("list", [])
            if not lists:
                log(f"BALANCE {acct} leeg: {d}")
                continue
            coins = lists[0].get("coin", [])
            for c in coins:
                coin = c["coin"]
                if coin in b:
                    avail = c.get("availableToWithdraw", c.get("availableBalance", c.get("walletBalance", 0)))
                    try:
                        b[coin] += float(avail or 0)
                    except:
                        pass
        except Exception as e:
            log(f"BALANCE FAIL {acct} {e}")
    log(f"BALANCE TOTAAL: {b}")
    return b

def get_price(symbol):
    d = get_public("/v5/market/tickers", {"category": "spot", "symbol": symbol})
    lst = d.get("result", {}).get("list", [])
    if not lst:
        raise Exception(f"Geen prijs voor {symbol}: {d}")
    return float(lst[0]["lastPrice"])

def place_buy(symbol, amount_quote):
    if amount_quote <= 0:
        return {"retCode": -1, "retMsg": "Geen saldo"}
    price = get_price(symbol)
    if price <= 0:
        return {"retCode": -1, "retMsg": "Geen geldige prijs"}
    if symbol == "PEPEUSDC":
        step = 1000
        chunk = CHUNK_PEPE
    else:
        step = 0.1
        chunk = CHUNK_XRP
    usable_quote = amount_quote * 0.998
    total_base = math.floor((usable_quote / price) / step) * step
    if total_base <= 0:
        return {"retCode": -1, "retMsg": f"Te weinig saldo: quote={amount_quote} prijs={price}"}
    done = 0
    res = {}
    log(f"BUY START {symbol} saldo={amount_quote} prijs={price} totaal_base={total_base}")
    while done < total_base:
        q = math.floor(min(chunk, total_base - done) / step) * step
        if q <= 0:
            break
        res = post("/v5/order/create", {"category": "spot", "symbol": symbol, "side": "Buy", "orderType": "Market", "qty": str(int(q) if step >= 1 else q)})
        log(f"ORDER Buy {q} {done+q}/{total_base} -> {res}")
        if res.get("retCode") != 0:
            log(f"BUY STOP: {res}")
            break
        done += q
        time.sleep(0.5)
    return res

def place_sell(symbol, amount_base):
    step = 1000 if symbol == "PEPEUSDC" else 0.1
    chunk = CHUNK_PEPE if symbol == "PEPEUSDC" else CHUNK_XRP
    total = math.floor(amount_base / step) * step
    if total <= 0:
        return {"retCode": -1, "retMsg": f"Te weinig base: {amount_base}"}
    done = 0
    res = {}
    log(f"SELL START {symbol} totaal_base={total} saldo_base={amount_base}")
    while done < total:
        q = math.floor(min(chunk, total - done) / step) * step
        if q <= 0:
            break
        res = post("/v5/order/create", {"category": "spot", "symbol": symbol, "side": "Sell", "orderType": "Market", "qty": str(int(q) if step >= 1 else q)})
        log(f"ORDER Sell {q} {done+q}/{total} -> {res}")
        if res.get("retCode") != 0:
            log(f"SELL STOP: {res}")
            break
        done += q
        time.sleep(0.5)
    return res

def get_candles(symbol, interval="15", limit=100):
    d = get_public("/v5/market/kline", {"category": "spot", "symbol": symbol, "interval": interval, "limit": str(limit)})
    lst = d.get("result", {}).get("list", [])
    out = []
    for k in reversed(lst):
        out.append({"open": float(k[1]), "high": float(k[2]), "low": float(k[3]), "close": float(k[4])})
    return out

def calc_signal(symbol, candles):
    trs = []
    for i in range(1, len(candles)):
        h, l, pc = candles[i]["high"], candles[i]["low"], candles[i-1]["close"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    if not trs:
        return "HOLD", 0, 0, "NONE"
    atr = sum(trs[-14:]) / len(trs[-14:])
    xatr = atr *
