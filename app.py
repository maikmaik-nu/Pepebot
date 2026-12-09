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
CHUNK_USDC = 10
CHUNK_USDT = 10
CHUNK_PEPE = 2500000
CHUNK_XRP = 100
check_lock = threading.Lock()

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
        try:
            requests.post(f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage", json={"chat_id": TELEGRAM_CHAT_ID, "text": m}, timeout=10)
        except:
            pass

def balance():
    # Alleen UNIFIED. Funding wordt nooit aangeraakt en blijft los groeien.
    try:
        d = get("/v5/account/wallet-balance", {"accountType": "UNIFIED"})
        coins = d.get("result", {}).get("list", [{}])[0].get("coin", [])
        b = {c["coin"]: float(c.get("walletBalance", 0) or 0) for c in coins}
        return b
    except Exception as e:
        log(f"BALANCE FAIL UNIFIED {e}")
        return {"USDC": 0, "PEPE": 0, "USDT": 0, "XRP": 0}

def place_buy(symbol, amount_quote):
    # Bij Bybit Market Buy is qty in USDC / USDT
    if amount_quote <= 0:
        return {}
    done = 0
    res = {}
    amount_quote = math.floor(amount_quote * 100) / 100
    chunk = CHUNK_USDC if symbol == "PEPEUSDC" else CHUNK_USDT
    while done < amount_quote:
        q = math.floor(min(chunk, amount_quote - done) * 100) / 100
        if q < 1:
            break
        res = post("/v5/order/create", {"category": "spot", "symbol": symbol, "side": "Buy", "orderType": "Market", "qty": str(q)})
        log(f"ORDER Buy {q} {done+q}/{amount_quote} -> {res}")
        if res.get("retCode") != 0:
            break
        done += q
        time.sleep(0.5)
    return res

def place_sell(symbol, amount_base):
    step = 1000 if symbol == "PEPEUSDC" else 0.1
    chunk = CHUNK_PEPE if symbol == "PEPEUSDC" else CHUNK_XRP
    total = math.floor(amount_base / step) * step
    if total <= 0:
        return {}
    done = 0
    res = {}
    while done < total:
        q = math.floor(min(chunk, total - done) / step) * step
        if q <= 0:
            break
        res = post("/v5/order/create", {"category": "spot", "symbol": symbol, "side": "Sell", "orderType": "Market", "qty": str(int(q) if step >= 1 else q)})
        log(f"ORDER Sell {q} {done+q}/{total} -> {res}")
        if res.get("retCode") != 0:
            break
        done += q
        time.sleep(0.5)
    return res

@app.route("/")
def home():
    return "Pepebot webhook live"

@app.route("/health")
def health():
    return "OK", 200

@app.route("/test-key")
def t():
    return jsonify(get("/v5/account/wallet-balance", {"accountType": "UNIFIED"}))

@app.route("/webhook", methods=["POST"])
def webhook():
    if not check_lock.acquire(blocking=False):
        return jsonify({"status": "busy"}), 200
    try:
        data = request.get_json(force=True, silent=True) or {}
        log(f"WEBHOOK BINNEN: {data}")
        if data.get("secret") != WEBHOOK_SECRET:
            return jsonify({"status": "verkeerde-secret"}), 200
        symbol = data.get("symbol", "")
        side = data.get("side", "").upper()
        b = balance()
        # PEPEUSDC = alleen USDC potje
        if symbol == "PEPEUSDC" and side == "BUY":
            usdc = b.get("USDC", 0)
            if usdc < 1:
                return jsonify({"status": "geen-USDC"})
            r = place_buy(symbol, usdc)
            if r.get("retCode") == 0:
                tg(f"PEPE GEKOCHT via TradingView voor {usdc} USDC")
            else:
                tg(f"BUY AFGEWEZEN: {r}")
            return jsonify({"status": "bought", "result": r})
        if symbol == "PEPEUSDC" and side == "SELL":
            pepe = b.get("PEPE", 0)
            if pepe < 1000:
                return jsonify({"status": "geen-PEPE"})
            r = place_sell(symbol, pepe)
            if r.get("retCode") == 0:
                tg(f"PEPE VERKOCHT via TradingView: {pepe}")
            else:
                tg(f"SELL AFGEWEZEN: {r}")
            return jsonify({"status": "sold", "result": r})
        # XRPUSDT = alleen USDT potje
        if symbol == "XRPUSDT" and side == "BUY":
            usdt = b.get("USDT", 0)
            if usdt < 1:
                return jsonify({"status": "geen-USDT"})
            r = place_buy(symbol, usdt)
            if r.get("retCode") == 0:
                tg(f"XRP GEKOCHT via TradingView voor {usdt} USDT")
            else:
                tg(f"BUY AFGEWEZEN: {r}")
            return jsonify({"status": "bought", "result": r})
        if symbol == "XRPUSDT" and side == "SELL":
            xrp = b.get("XRP", 0)
            if xrp < 1:
                return jsonify({"status": "geen-XRP"})
            r = place_sell(symbol, xrp)
            if r.get("retCode") == 0:
                tg(f"XRP VERKOCHT via TradingView: {xrp}")
            else:
                tg(f"SELL AFGEWEZEN: {r}")
            return jsonify({"status": "sold", "result": r})
        return jsonify({"status": "onbekend-signaal"})
    except Exception as e:
        log(f"WEBHOOK FAIL {e}")
        return jsonify({"status": "fail", "error": str(e)})
    finally:
        check_lock.release()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", 10000)))
