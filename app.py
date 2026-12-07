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
CHUNK_USDC = 10
CHUNK_PEPE = 2500000
check_lock = threading.Lock()

# UT BOT instellingen
UT_ATR = 14
UT_MULT = 4

# Onthoud op welke dichte candle we al gehandeld hebben
# Zo handelt hij maar 1x per candle en vreet hij geen winst op
LAST_TRADED_CANDLE = None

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
        return {"USDC": 0, "PEPE": 0}

def candles():
    d = get("/v5/market/kline", {"category": "spot", "symbol": SYMBOL, "interval": "15", "limit": 200})
    lst = sorted(d.get("result", {}).get("list", []), key=lambda x: int(x[0]))
    if len(lst) < 50:
        return [], [], [], None
    # AANPASSING: laatste candle is nog open, die negeren we.
    # Voorlaatste is de laatste DICHTE candle, net als TradingView.
    closed = lst[:-1]
    candle_id = closed[-1][0]
    closes = [float(x[4]) for x in closed]
    highs = [float(x[2]) for x in closed]
    lows = [float(x[3]) for x in closed]
    return closes, highs, lows, candle_id

def utbot():
    closes, highs, lows, candle_id = candles()
    if len(closes) < 50:
        return False, False, 0, None
    n = len(closes)
    trs = [0.0] * n
    for i in range(1, n):
        trs[i] = max(highs[i] - lows[i], abs(highs[i] - closes[i-1]), abs(lows[i] - closes[i-1]))
    atr = [0.0] * n
    atr[UT_ATR] = sum(trs[1:UT_ATR+1]) / UT_ATR
    for i in range(UT_ATR+1, n):
        atr[i] = (atr[i-1] * (UT_ATR-1) + trs[i]) / UT_ATR
    stops = [0.0] * n
    stops[UT_ATR] = closes[UT_ATR] - UT_MULT * atr[UT_ATR]
    for i in range(UT_ATR+1, n):
        c = closes[i]
        pc = closes[i-1]
        ps = stops[i-1]
        nLoss = UT_MULT * atr[i]
        if c > ps and pc > ps:
            stops[i] = max(ps, c - nLoss)
        elif c < ps and pc < ps:
            stops[i] = min(ps, c + nLoss)
        elif c > ps:
            stops[i] = c - nLoss
        else:
            stops[i] = c + nLoss
    ut_buy = closes[-1] > stops[-1]
    ut_sell = closes[-1] < stops[-1]
    log(f"UTBOT DICHTE CANDLE {candle_id}: PRICE={closes[-1]} STOP={stops[-1]} BUY={ut_buy} SELL={ut_sell}")
    return ut_buy, ut_sell, closes[-1], candle_id

def place_buy(price, amount_usdc):
    # Bij 【entity-Bybit¦canonical_name=Bybit】 Market Buy is qty in USDC
    if amount_usdc <= 0:
        return {}
    done = 0
    res = {}
    # FIX: rond totaal eerst af op 2 decimalen
    amount_usdc = math.floor(amount_usdc * 100) / 100
    while done < amount_usdc:
        # FIX: 170148 - max 2 decimalen, altijd naar beneden afronden
        q = math.floor(min(CHUNK_USDC, amount_usdc - done) * 100) / 100
        if q < 1:
            break
        res = post("/v5/order/create", {"category": "spot", "symbol": SYMBOL, "side": "Buy", "orderType": "Market", "qty": str(q)})
        log(f"ORDER Buy {q} USDC {done+q}/{amount_usdc} USDC -> {res}")
        if res.get("retCode") != 0:
            break
        done += q
        time.sleep(0.5)
    return res

def place_sell(price, amount_pepe):
    total = math.floor(amount_pepe / 1000) * 1000
    if total <= 0:
        return {}
    done = 0
    res = {}
    while done < total:
        q = math.floor(min(CHUNK_PEPE, total - done) / 1000) * 1000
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
    global LAST_TRADED_CANDLE
    if not check_lock.acquire(blocking=False):
        return {"status": "busy"}
    try:
        try:
            b = balance()
            usdc = b.get("USDC", 0)
            pepe = b.get("PEPE", 0)
            ut_buy, ut_sell, prijs, candle_id = utbot()
            log(f"CHECK: USDC={usdc} PEPE={pepe} PRICE={prijs} BUY={ut_buy} SELL={ut_sell} CANDLE={candle_id} LAST={LAST_TRADED_CANDLE}")
            # AANPASSING: al op deze dichte candle gehandeld? Dan niks doen.
            if candle_id is not None and candle_id == LAST_TRADED_CANDLE:
                return {"status": "al-gehandeld-deze-candle"}
            if ut_buy and usdc >= 1 and pepe < 1000:
                r = place_buy(prijs, usdc)
                if r.get("retCode") == 0:
                    LAST_TRADED_CANDLE = candle_id
                    tg(f"PEPE GEKOCHT voor {usdc} USDC @ {prijs}")
                else:
                    tg(f"BUY AFGEWEZEN: {r}")
                return {"status": "bought", "result": r}
            if ut_sell and pepe >= 1000:
                r = place_sell(prijs, pepe)
                if r.get("retCode") == 0:
                    LAST_TRADED_CANDLE = candle_id
                    tg(f"PEPE VERKOCHT: {pepe} @ {prijs}")
                else:
                    tg(f"SELL AFGEWEZEN: {r}")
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

threading.Thread(target=loop, daemon=True).start()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", 10000)))
