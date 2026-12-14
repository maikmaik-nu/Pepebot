import os, time, math, hmac, hashlib, threading, requests, json, re
from flask import Flask, request, jsonify

app = Flask(__name__)

API_KEY = (os.getenv("BYBIT_API_KEY") or "").strip()
API_SECRET = (os.getenv("BYBIT_API_SECRET") or "").strip()
WEBHOOK_SECRET = (os.getenv("WEBHOOK_SECRET") or "pepe123").strip()
BASE_URL = "https://api.bybit.eu"
TELEGRAM_TOKEN = (os.getenv("TELEGRAM_TOKEN") or "").strip()
TELEGRAM_CHAT_ID = (os.getenv("TELEGRAM_CHAT_ID") or "").strip()

RECV_WINDOW = "5000"
CHUNK_PEPE = 2500000
CHUNK_XRP = 100
check_lock = threading.Lock()
_last_webhook = {}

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
        r = requests.get(BASE_URL + path, params=params, timeout=10)
        return r.json()
    except Exception as e:
        log(f"PUBLIC GET FAIL {path} {e}")
        return {}

def get(path, params={}):
    t = str(int(time.time() * 1000))
    h = {"X-BAPI-API-KEY": API_KEY, "X-BAPI-SIGN": sign_get(params, t), "X-BAPI-TIMESTAMP": t, "X-BAPI-RECV-WINDOW": RECV_WINDOW}
    try:
        r = requests.get(BASE_URL + path, params=params, headers=h, timeout=10)
        return r.json()
    except Exception as e:
        log(f"GET FAIL {path} {e}")
        return {}

def post(path, body={}):
    t = str(int(time.time() * 1000))
    body_str = json.dumps(body, separators=(',', ':')) if body else ""
    h = {"X-BAPI-API-KEY": API_KEY, "X-BAPI-SIGN": sign_post(body_str, t), "X-BAPI-TIMESTAMP": t, "X-BAPI-RECV-WINDOW": RECV_WINDOW, "Content-Type": "application/json"}
    try:
        r = requests.post(BASE_URL + path, data=body_str, headers=h, timeout=10)
        return r.json()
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
    # Probeer UNIFIED, daarna FUND. Log alles rauw zodat we zien wat Bybit echt stuurt.
    for acct in ["UNIFIED", "FUND"]:
        d = get("/v5/account/wallet-balance", {"accountType": acct})
        log(f"BALANCE {acct} RAW: {d}")
        if d.get("retCode") != 0:
            continue
        lists = d.get("result", {}).get("list", [])
        for item in lists:
            coins = item.get("coin", [])
            for c in coins:
                coin = c.get("coin", "")
                if coin not in b:
                    continue
                # Pak wat er ook maar in zit, niet alleen availableToWithdraw
                vals = []
                for k in ["availableToWithdraw", "availableBalance", "walletBalance", "equity", "usdValue"]:
                    try:
                        v = c.get(k)
                        if v is None or v == "":
                            continue
                        vals.append(float(v))
                    except:
                        pass
                if vals:
                    # Tel niet dubbel als we FUND + UNIFIED allebei doen: neem max per account, tel alleen op als nog 0
                    if b[coin] == 0:
                        b[coin] = max(vals)
                    else:
                        b[coin] = max(b[coin], max(vals))
    log(f"BALANCE TOTAAL: {b}")
    return b

def get_price(symbol):
    d = get_public("/v5/market/tickers", {"category": "spot", "symbol": symbol})
    lst = d.get("result", {}).get("list", [])
    if not lst:
        raise Exception(f"Geen prijs voor {symbol}: {d}")
    return float(lst[0]["lastPrice"])

def fmt_qty(q, step):
    if step >= 1:
        return str(int(round(q)))
    decimals = int(round(-math.log10(step)))
    return f"{round(q, decimals):.{decimals}f}"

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
        res = post("/v5/order/create", {"category": "spot", "symbol": symbol, "side": "Buy", "orderType": "Market", "qty": fmt_qty(q, step)})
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
        res = post("/v5/order/create", {"category": "spot", "symbol": symbol, "side": "Sell", "orderType": "Market", "qty": fmt_qty(q, step)})
        log(f"ORDER Sell {q} {done+q}/{total} -> {res}")
        if res.get("retCode") != 0:
            log(f"SELL STOP: {res}")
            break
        done += q
        time.sleep(0.5)
    return res

def check_once():
    b = balance()
    log(f"CHECK: USDT={b.get('USDT',0)} USDC={b.get('USDC',0)} PEPE={b.get('PEPE',0)} XRP={b.get('XRP',0)}")

def loop():
    while True:
        try:
            check_once()
        except Exception as e:
            log(f"LOOP FAIL {e}")
        time.sleep(60)

@app.route("/")
def home():
    return "Pepebot webhook live"

@app.route("/health")
def health():
    return "OK", 200

@app.route("/status")
def status():
    return jsonify({"balance": balance()})

def parse_webhook():
    data = request.get_json(force=True, silent=True)
    if isinstance(data, dict) and data:
        return data
    raw = request.get_data(as_text=True) or ""
    log(f"WEBHOOK RAW TEXT: {raw}")
    if not raw:
        return {}
    try:
        j = json.loads(raw)
        if isinstance(j, dict):
            return j
    except:
        pass
    out = {}
    if "pepe123" in raw:
        out["secret"] = "pepe123"
    m_sym = re.search(r'(PEPEUSDC|XRPUSDT|PEPE|XRP)', raw.upper())
    if m_sym:
        sym = m_sym.group(1)
        if sym == "PEPE":
            sym = "PEPEUSDC"
        if sym == "XRP":
            sym = "XRPUSDT"
        out["symbol"] = sym
    if "SELL" in raw.upper():
        out["side"] = "SELL"
    elif "BUY" in raw.upper():
        out["side"] = "BUY"
    return out

@app.route("/webhook", methods=["POST"])
def webhook():
    raw = request.get_data(as_text=True) or ""
    log(f"WEBHOOK BINNEN RAW: {raw}")
    got_lock = check_lock.acquire(blocking=True, timeout=120)
    if not got_lock:
        log("WEBHOOK BUSY")
        tg("WEBHOOK BUSY - signaal gemist")
        return jsonify({"status": "busy"}), 429
    try:
        data = parse_webhook()
        if isinstance(data, dict):
            if "symbol" in data:
                data["symbol"] = str(data["symbol"]).upper().strip().replace(".P", "")
                if data["symbol"] == "PEPE":
                    data["symbol"] = "PEPEUSDC"
                if data["symbol"] == "XRP":
                    data["symbol"] = "XRPUSDT"
            if "side" in data:
                data["side"] = str(data["side"]).upper().strip()
        log(f"WEBHOOK BINNEN: {data}")
        if data.get("secret") != WEBHOOK_SECRET:
            log(f"WEBHOOK VERKEERDE SECRET: {data}")
            tg(f"WEBHOOK VERKEERDE SECRET: {data}")
            return jsonify({"status": "verkeerde-secret"}), 200
        symbol = data.get("symbol", "")
        side = data.get("side", "").upper()
        key = f"{symbol}-{side}"
        now = time.time()
        if key in _last_webhook and now - _last_webhook[key] < 30:
            log(f"WEBHOOK DUBBEL genegeerd: {key}")
            return jsonify({"status": "dubbel-genegeerd"})
        _last_webhook[key] = now
        b = balance()
        if symbol == "PEPEUSDC" and side == "BUY":
            usdc = b.get("USDC", 0)
            if usdc < 1:
                log(f"BUY PEPE AFGEWEZEN geen-USDC saldo={b}")
                tg(f"BUY PEPE AFGEWEZEN geen-USDC saldo={b}")
                return jsonify({"status": "geen-USDC", "balance": b})
            r = place_buy(symbol, usdc)
            if r.get("retCode") == 0:
                tg(f"PEPE GEKOCHT via 【entity-TradingView¦canonical_name=TradingView】 voor {usdc} USDC")
            else:
                tg(f"BUY AFGEWEZEN: {r}")
            return jsonify({"status": "bought", "result": r})
        if symbol == "PEPEUSDC" and side == "SELL":
            pepe = b.get("PEPE", 0)
            if pepe < 1000:
                log(f"SELL PEPE AFGEWEZEN geen-PEPE saldo={b}")
                tg(f"SELL PEPE AFGEWEZEN geen-PEPE saldo={b}")
                return jsonify({"status": "geen-PEPE", "balance": b})
            r = place_sell(symbol, pepe)
            if r.get("retCode") == 0:
                tg("PEPE VERKOCHT via 【entity-TradingView¦canonical_name=TradingView】")
            else:
                tg(f"SELL AFGEWEZEN: {r}")
            return jsonify({"status": "sold", "result": r})
        if symbol == "XRPUSDT" and side == "BUY":
            usdt = b.get("USDT", 0)
            if usdt < 1:
                log(f"BUY XRP AFGEWEZEN geen-USDT saldo={b}")
                tg(f"BUY XRP AFGEWEZEN geen-USDT saldo={b}")
                return jsonify({"status": "geen-USDT", "balance": b})
            r = place_buy(symbol, usdt)
            if r.get("retCode") == 0:
                tg(f"XRP GEKOCHT via 【entity-TradingView¦canonical_name=TradingView】 voor {usdt} USDT")
            else:
                tg(f"BUY AFGEWEZEN: {r}")
            return jsonify({"status": "bought", "result": r})
        if symbol == "XRPUSDT" and side == "SELL":
            xrp = b.get("XRP", 0)
            if xrp < 1:
                log(f"SELL XRP AFGEWEZEN geen-XRP saldo={b}")
                tg(f"SELL XRP AFGEWEZEN geen-XRP saldo={b}")
                return jsonify({"status": "geen-XRP", "balance": b})
            r = place_sell(symbol, xrp)
            if r.get("retCode") == 0:
                tg("XRP VERKOCHT via 【entity-TradingView¦canonical_name=TradingView】")
            else:
                tg(f"SELL AFGEWEZEN: {r}")
            return jsonify({"status": "sold", "result": r})
        log(f"WEBHOOK ONBEKEND SIGNAAL: {data} saldo={b}")
        tg(f"WEBHOOK ONBEKEND SIGNAAL: {data}")
        return jsonify({"status": "onbekend-signaal"})
    except Exception as e:
        log(f"WEBHOOK FAIL {e}")
        tg(f"WEBHOOK FAIL {e}")
        return jsonify({"status": "fail", "error": str(e)})
    finally:
        check_lock.release()

_loop_started = False
def start_loop():
    global _loop_started
    if not _loop_started:
        _loop_started = True
        threading.Thread(target=loop, daemon=True).start()

start_loop()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", 10000)), threaded=True)
