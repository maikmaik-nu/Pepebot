import os, time, math, hmac, hashlib, threading, requests, json
from flask import Flask, jsonify

app = Flask(__name__)

API_KEY = os.getenv("BYBIT_API_KEY", "")
API_SECRET = os.getenv("BYBIT_API_SECRET", "")
BASE_URL = "https://api.bybit.eu"
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

SYMBOL = "PEPEUSDC"
RECV_WINDOW = "5000"
CHUNK = 200000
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
    h = {
        "X-BAPI-API-KEY": API_KEY,
        "X-BAPI-SIGN": sign_get(params, t),
        "X-BAPI-TIMESTAMP": t,
        "X-BAPI-RECV-WINDOW": RECV_WINDOW
    }
    return requests.get(BASE_URL + path, params=params, headers=h, timeout=10).json()

def post(path, body={}):
    t = str(int(time.time() * 1000))
    body_str = json.dumps(body, separators=(',', ':')) if body else ""
    h = {
        "X-BAPI-API-KEY": API_KEY,
        "X-BAPI-SIGN": sign_post(body_str, t),
        "X-BAPI-TIMESTAMP": t,
        "X-BAPI-RECV-WINDOW": RECV_WINDOW,
        "Content-Type": "application/json"
    }
    return requests.post(BASE_URL + path, data=body_str, headers=h, timeout=10).json()

def tg(m):
    if TELEGRAM_TOKEN and TELEGRAM_CHAT_ID:
        try:
            requests.post(
                f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
                json={"chat_id": TELEGRAM_CHAT_ID, "text": m},
                timeout=10
            )
        except:
            pass

def balance():
    for acc in ["UNIFIED", "SPOT"]:
        try:
            d = get("/v5/account/wallet-balance", {"accountType": acc})
            coins = d.get("result", {}).get("list", [{}])[0].get("coin", [])
            b = {c["coin"]: float(c.get("walletBalance", 0) or 0) for c in coins}
            if b.get("USDC", 0) > 0 or b.get("PEPE", 0) > 0:
                return b
        except Exception as e:
            log(f"BALANCE FAIL {acc} {e}")
    return {"USDC": 0, "PEPE": 0}

def candles():
    d = get("/v5/market/kline", {"category": "spot", "symbol": SYMBOL, "interval": "15", "limit": 200})
    lst = sorted(d.get("result", {}).get("list", []), key=lambda x: int(x[0]))
    if len(lst) < 50:
        return [], [], []
    return [float(x[4]) for x in lst], [float(x[2]) for x in lst], [float(x[3]) for x in lst]

def signal():
    closes_all, highs_all, lows_all = candles()
    if len(closes_all) < 50:
        return False, False, 0

    # LIVE - lopende candle meenemen, exact zoals TradingView het tekent
    closes = closes_all
    highs = highs_all
    lows = lows_all
    n = len(closes)

    # True Range
    trs = [0.0] * n
    for i in range(1, n):
        trs[i] = max(highs[i] - lows[i], abs(highs[i] - closes[i-1]), abs(lows[i] - closes[i-1]))

    # Wilder's ATR 14 = RMA, exact zoals TradingView ta.atr(14)
    atr = [0.0] * n
    atr[14] = sum(trs[1:15]) / 14
    for i in range(15, n):
        atr[i] = (atr[i-1] * 13 + trs[i]) / 14

    # UT Bot trailing stop, factor 4 - exact Pine logica
    stops = [0.0] * n
    stops[14] = closes[14] - 4 * atr[14]
    for i in range(15, n):
        c = closes[i]
        pc = closes[i-1]
        ps = stops[i-1]
        nLoss = 4 * atr[i]
        if c > ps and pc > ps:
            stops[i] = max(ps, c - nLoss)
        elif c < ps and pc < ps:
            stops[i] = min(ps, c + nLoss)
        elif c > ps:
            stops[i] = c - nLoss
        else:
            stops[i] = c + nLoss

    # SIGNAAL-AAN, geen crossover - hij mist nooit een signaal
    ut_buy = closes[-1] > stops[-1]
    ut_sell = closes[-1] < stops[-1]

    log(f"SIGNAL: PRICE={closes[-1]} STOP={stops[-1]} BUY={ut_buy} SELL={ut_sell}")
    return ut_buy, ut_sell, closes[-1]

def place_buy(price, amount):
    total = math.floor((amount / price) / 1000) * 1000
    if total <= 0:
        return {}
    done = 0
    res = {}
    while done < total:
        q = math.floor(min(CHUNK, total - done) / 1000) * 1000
        if q <= 0:
            break
        res = post("/v5/order/create", {"category": "spot", "symbol": SYMBOL, "side": "Buy", "orderType": "Market", "qty": str(int(q))})
        log(f"ORDER Buy {q} {done+q}/{total} -> {res}")
        if res.get("retCode") != 0:
            break
        done += q
        time.sleep(0.5)
    return res

def place_sell(price, amount):
    total = math.floor(amount / 1000) * 1000
    if total <= 0:
        return {}
    done = 0
    res = {}
    while done < total:
        q = math.floor(min(CHUNK, total - done) / 1000) * 1000
        if q <= 0:
            break
        res = post("/v5/order/create", {"category": "spot", "symbol": SYMBOL, "side": "Sell", "orderType": "Market", "qty": str(int(q))})
        log(f"ORDER Sell {q} {done+q}/{total} -> {res}")
        if res.get("retCode") != 0:
            break
        done += q
        time.sleep(0.5)
    return res

def check():
    if not check_lock.acquire(blocking=False):
        return {"status": "busy"}
    try:
        try:
            b = balance()
            usdc = b.get("USDC", 0)
            pepe = b.get("PEPE", 0)
            ut_buy, ut_sell, prijs = signal()
            log(f"CHECK: USDC={usdc} PEPE={pepe} PRICE={prijs} BUY={ut_buy} SELL={ut_sell}")

            # RENTE-OP-RENTE: altijd hele saldo
            # Buy als signaal aan staat en je geen PEPE hebt
            if ut_buy and usdc >= 1 and pepe < 1000:
                r = place_buy(prijs, usdc)
                tg(f"PEPE GEKOCHT voor {usdc} USDC @ {prijs}" if r.get("retCode") == 0 else f"BUY AFGEWEZEN: {r}")
                return {"status": "bought", "result": r}

            # Sell als signaal aan staat en je wel PEPE hebt
            if ut_sell and pepe >= 1000:
                r = place_sell(prijs, pepe)
                tg(f"PEPE VERKOCHT: {pepe} @ {prijs}" if r.get("retCode") == 0 else f"SELL AFGEWEZEN: {r}")
                return {"status": "sold", "result": r}

            return {"status": "no-trade"}
        except Exception as e:
            log(f"CHECK FAIL {e}")
            return {"status": "fail", "error": str(e)}
    finally:
        check_lock.release()

def loop():
    while True:
        check()
        time.sleep(60)

@app.route("/")
def home():
    return "Pepebot-3 live"

@app.route("/health")
def health():
    return "OK", 200

@app.route("/check")
def c():
    return jsonify(check())

@app.route("/test-key")
def t():
    return jsonify(get("/v5/account/wallet-balance", {"accountType": "UNIFIED"}))

# Start bij import, anders draait hij op Render met gunicorn nooit
threading.Thread(target=loop, daemon=True).start()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", 10000)))
