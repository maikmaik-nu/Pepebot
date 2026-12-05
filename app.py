import os, time, math, hmac, hashlib, threading, requests, json
from flask import Flask, jsonify, request

app = Flask(__name__)

API_KEY = os.getenv("BYBIT_API_KEY", "")
API_SECRET = os.getenv("BYBIT_API_SECRET", "")
BASE_URL = "https://api.bybit.eu"
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

# In 【entity-TradingView¦canonical_name=TradingView】 gebruiken: BYBIT:PEPEUSDC - 15m - UT Bot Alerts 4 / 14
SYMBOL = "PEPEUSDC"
RECV_WINDOW = "5000"
CHUNK_USDC = 10
CHUNK_PEPE = 2500000
MIN_USDC = 5
PEPE_STEP = 1000
check_lock = threading.Lock()
last_candle = 0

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
    # 1000 i.p.v. 200: zelfde lange historie als TradingView voor ATR / stop
    d = get("/v5/market/kline", {"category": "spot", "symbol": SYMBOL, "interval": "15", "limit": 1000})
    lst = sorted(d.get("result", {}).get("list", []), key=lambda x: int(x[0]))
    if len(lst) < 50:
        return [], [], [], []
    return [float(x[4]) for x in lst], [float(x[2]) for x in lst], [float(x[3]) for x in lst], [int(x[0]) for x in lst]

def signal():
    closes_all, highs_all, lows_all, times_all = candles()
    if len(closes_all) < 50:
        return False, False, 0, 0
    # Laatste open candle weggooien, alleen gesloten candles - net als TradingView op bar close
    closes = closes_all[:-1]
    highs = highs_all[:-1]
    lows = lows_all[:-1]
    candle_time = times_all[-2]

    n = len(closes)
    trs = [0.0] * n
    for i in range(1, n):
        trs[i] = max(highs[i] - lows[i], abs(highs[i] - closes[i-1]), abs(lows[i] - closes[i-1]))
    atr = [0.0] * n
    atr[14] = sum(trs[1:15]) / 14
    for i in range(15, n):
        atr[i] = (atr[i-1] * 13 + trs[i]) / 14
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
    ut_buy = closes[-1] > stops[-1]
    ut_sell = closes[-1] < stops[-1]
    log(f"SIGNAL: PRICE={closes[-1]} STOP={stops[-1]} BUY={ut_buy} SELL={ut_sell} CANDLE={candle_time}")
    return ut_buy, ut_sell, closes[-1], candle_time

def place_buy(price, amount_usdc):
    if amount_usdc < MIN_USDC:
        log(f"BUY SKIP: {amount_usdc} USDC te klein, min is {MIN_USDC}")
        return {}
    done_usdc = 0
    res = {}
    while done_usdc < amount_usdc:
        rest = amount_usdc - done_usdc
        q_usdc = min(CHUNK_USDC, rest)
        if rest - q_usdc > 0 and rest - q_usdc < MIN_USDC:
            q_usdc = rest
        q_pepe = math.floor((q_usdc / price) / PEPE_STEP) * PEPE_STEP
        if q_pepe <= 0 or q_pepe * price < MIN_USDC:
            break
        res = post("/v5/order/create", {"category": "spot", "symbol": SYMBOL, "side": "Buy", "orderType": "Market", "qty": str(int(q_pepe))})
        log(f"ORDER Buy {q_pepe} PEPE (~{q_usdc} USDC) {done_usdc+q_usdc}/{amount_usdc} USDC -> {res}")
        if res.get("retCode") != 0:
            break
        done_usdc += q_usdc
        time.sleep(0.5)
    return res

def place_sell(price, amount_pepe):
    total = math.floor(amount_pepe / PEPE_STEP) * PEPE_STEP
    if total <= 0 or total * price < MIN_USDC:
        log(f"SELL SKIP: {total} PEPE te klein, waarde < {MIN_USDC} USDC")
        return {}
    done = 0
    res = {}
    while done < total:
        rest = total - done
        q = math.floor(min(CHUNK_PEPE, rest) / PEPE_STEP) * PEPE_STEP
        if rest - q > 0 and (rest - q) * price < MIN_USDC:
            q = math.floor(rest / PEPE_STEP) * PEPE_STEP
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
    global last_candle
    if not check_lock.acquire(blocking=False):
        return {"status": "busy"}
    try:
        try:
            b = balance()
            usdc = b.get("USDC", 0)
            pepe = b.get("PEPE", 0)
            ut_buy, ut_sell, prijs, candle_time = signal()
            log(f"CHECK: USDC={usdc} PEPE={pepe} PRICE={prijs} BUY={ut_buy} SELL={ut_sell}")

            if candle_time == 0 or candle_time == last_candle:
                return {"status": "no-trade", "reason": "candle al gehandeld"}

            if ut_buy and usdc >= MIN_USDC:
                r = place_buy(prijs, usdc)
                if r.get("retCode") == 0:
                    last_candle = candle_time
                    tg(f"PEPE GEKOCHT voor {usdc} USDC @ {prijs}")
                else:
                    tg(f"BUY AFGEWEZEN: {r}")
                return {"status": "bought", "result": r}

            if ut_sell and pepe * prijs >= MIN_USDC:
                r = place_sell(prijs, pepe)
                if r.get("retCode") == 0:
                    last_candle = candle_time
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
        # Wacht tot vlak na candle-sluiting: :01, :16, :31, :46
        # Zelfde gesloten candle als TradingView ziet
        now = time.time()
        next_close = ((int(now // 900) + 1) * 900) + 5
        sleep_s = max(1, next_close - now)
        time.sleep(sleep_s)
        check()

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
