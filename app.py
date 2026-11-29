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

bought_price = 0
bought_qty = 0
check_lock = threading.Lock()

def log(m):
    print(m, flush=True)

def sign_get(params, t):
    q = "&".join(f"{k}={v}" for k, v in sorted(params.items()))
    payload = f"{t}{API_KEY}{RECV_WINDOW}{q}"
    return hmac.new(API_SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()

def sign_post(body, t):
    payload = f"{t}{API_KEY}{RECV_WINDOW}{body}"
    return hmac.new(API_SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()

def get_wallet():
    t = str(int(time.time() * 1000))
    params = {"accountType": "UNIFIED"}
    headers = {
        "X-BAPI-API-KEY": API_KEY,
        "X-BAPI-TIMESTAMP": t,
        "X-BAPI-RECV-WINDOW": RECV_WINDOW,
        "X-BAPI-SIGN": sign_get(params, t),
    }
    r = requests.get(f"{BASE_URL}/v5/account/wallet-balance", params=params, headers=headers, timeout=10)
    j = r.json()
    if j.get("retCode") != 0:
        log(f"Balance fail SPOT: {j}")
        return 0.0, 0.0
    usdc = 0.0
    pepe = 0.0
    try:
        coins = j["result"]["list"][0]["coin"]
        for c in coins:
            if c["coin"] == "USDC":
                usdc = float(c.get("walletBalance", 0))
            if c["coin"] == "PEPE":
                pepe = float(c.get("walletBalance", 0))
    except Exception as e:
        log(f"Wallet parse fail: {e}")
    return usdc, pepe

def get_price():
    try:
        r = requests.get(f"{BASE_URL}/v5/market/tickers", params={"category": "spot", "symbol": SYMBOL}, timeout=10)
        j = r.json()
        return float(j["result"]["list"][0]["lastPrice"])
    except Exception as e:
        log(f"Price fail: {e}")
        return 0.0

def send_telegram(msg):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        return
    try:
        requests.post(f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
                      data={"chat_id": TELEGRAM_CHAT_ID, "text": msg}, timeout=10)
    except Exception as e:
        log(f"Telegram fail: {e}")

def get_klines():
    try:
        r = requests.get(f"{BASE_URL}/v5/market/kline",
                         params={"category": "spot", "symbol": SYMBOL, "interval": "15", "limit": 200}, timeout=10)
        j = r.json()
        rows = j["result"]["list"]
        rows = sorted(rows, key=lambda x: int(x[0]))
        return rows
    except Exception as e:
        log(f"Kline fail: {e}")
        return []

def get_signal():
    # ALLEEN UT Bot (key value 4, ATR period 14, factor 1)
    rows = get_klines()
    if len(rows) < 50:
        return False, 0.0

    closes = [float(x[4]) for x in rows]
    highs = [float(x[2]) for x in rows]
    lows = [float(x[3]) for x in rows]

    a = 4
    c = 14
    ut_tr = []
    for i in range(len(closes)):
        if i == 0:
            ut_tr.append(highs[i] - lows[i])
        else:
            ut_tr.append(max(highs[i] - lows[i], abs(highs[i] - closes[i-1]), abs(lows[i] - closes[i-1])))
    xatr = []
    for i in range(len(ut_tr)):
        if i < c:
            xatr.append(sum(ut_tr[:i+1]) / (i+1))
        else:
            xatr.append((xatr[-1] * (c - 1) + ut_tr[i]) / c)
    nloss = [a * xatr[i] for i in range(len(closes))]
    src = closes
    trailing = [0.0] * len(closes)
    ut_up = [True] * len(closes)
    for i in range(1, len(closes)):
        if src[i] > trailing[i-1]:
            trailing[i] = max(trailing[i-1], src[i] - nloss[i])
            ut_up[i] = True
        elif src[i] < trailing[i-1]:
            trailing[i] = min(trailing[i-1], src[i] + nloss[i])
            ut_up[i] = False
        else:
            trailing[i] = trailing[i-1]
            ut_up[i] = ut_up[i-1]
    ut_buy = ut_up[-1]

    return ut_buy, closes[-1]

def place_buy(price, amount):
    global bought_price, bought_qty
    total = math.floor((amount / price) / 1000) * 1000
    if total <= 0:
        return {"ok": False, "msg": "qty 0"}
    done = 0
    results = []
    while done < total:
        q = math.floor(min(2500000, total - done) / 1000) * 1000
        if q <= 0:
            break
        t = str(int(time.time() * 1000))
        body_obj = {"category": "spot", "symbol": SYMBOL, "side": "Buy", "orderType": "Market", "qty": str(int(q))}
        body = json.dumps(body_obj)
        headers = {
            "X-BAPI-API-KEY": API_KEY,
            "X-BAPI-TIMESTAMP": t,
            "X-BAPI-RECV-WINDOW": RECV_WINDOW,
            "X-BAPI-SIGN": sign_post(body, t),
            "Content-Type": "application/json",
        }
        try:
            r = requests.post(f"{BASE_URL}/v5/order/create", data=body, headers=headers, timeout=10)
            j = r.json()
            log(f"BUY part {q}: {j}")
            results.append(j)
            if j.get("retCode") == 0:
                done += q
            else:
                return {"ok": False, "msg": str(j), "done": done}
        except Exception as e:
            log(f"BUY fail: {e}")
            return {"ok": False, "msg": str(e), "done": done}
        time.sleep(0.5)
    bought_price = price
    bought_qty = done
    send_telegram(f"PEPE GEKOCHT\nPrijs: {price}\nQty: {done}")
    return {"ok": True, "done": done, "parts": results}

def place_sell(price, qty):
    total = math.floor(qty / 1000) * 1000
    if total <= 0:
        return {"ok": False, "msg": "qty 0"}
    done = 0
    results = []
    while done < total:
        q = math.floor(min(2500000, total - done) / 1000) * 1000
        if q <= 0:
            break
        t = str(int(time.time() * 1000))
        body_obj = {"category": "spot", "symbol": SYMBOL, "side": "Sell", "orderType": "Market", "qty": str(int(q))}
        body = json.dumps(body_obj)
        headers = {
            "X-BAPI-API-KEY": API_KEY,
            "X-BAPI-TIMESTAMP": t,
            "X-BAPI-RECV-WINDOW": RECV_WINDOW,
            "X-BAPI-SIGN": sign_post(body, t),
            "Content-Type": "application/json",
        }
        try:
            r = requests.post(f"{BASE_URL}/v5/order/create", data=body, headers=headers, timeout=10)
            j = r.json()
            log(f"SELL part {q}: {j}")
            results.append(j)
            if j.get("retCode") == 0:
                done += q
            else:
                return {"ok": False, "msg": str(j), "done": done}
        except Exception as e:
            log(f"SELL fail: {e}")
            return {"ok": False, "msg": str(e), "done": done}
        time.sleep(0.5)
    send_telegram(f"PEPE VERKOCHT\nPrijs: {price}\nQty: {done}")
    return {"ok": True, "done": done, "parts": results}

def check():
    global bought_price, bought_qty
    if not check_lock.acquire(blocking=False):
        return
    try:
        prijs = get_price()
        if prijs == 0:
            return
        usdc, pepe = get_wallet()
        log(f"CHECK: USDT 0.0 USDC={usdc} PEPE={pepe}")
        ut, live = get_signal()
        up = ut
        down = (not ut)
        log(f"SYMBOL PEPEUSDC UP={up} UT={ut} LIVE={live} PRIJS={prijs}")
        if usdc >= 1:
            log(f"ORDER Buy qty={math.floor((usdc/prijs)/1000)*1000} amount={usdc}")
        # RENTE-OP-RENTE: tradet met hele saldo
        if up and usdc >= 1 and pepe == 0:
            r = place_buy(prijs, usdc)
            if not r.get("ok"):
                log(f"BUY afgewezen - {r.get('msg')}")
        elif down and pepe >= 1:
            r = place_sell(prijs, pepe)
            if not r.get("ok"):
                log(f"SELL afgewezen - {r.get('msg')}")
        else:
            log(f"No trade: up={up} down={down} usdc={usdc} pepe={pepe}")
    except Exception as e:
        log(f"Check fail: {e}")
    finally:
        check_lock.release()

@app.route("/")
def index():
    return jsonify({"status": "live", "symbol": SYMBOL})

@app.route("/buy")
def buy():
    check()
    return jsonify({"ok": True})

@app.route("/sell")
def sell():
    prijs = get_price()
    _, pepe = get_wallet()
    if pepe >= 1:
        return jsonify(place_sell(prijs, pepe))
    return jsonify({"ok": False, "msg": "geen PEPE"})

@app.route("/check")
def check_route():
    check()
    return jsonify({"ok": True})

if __name__ == "__main__":
    check()
    while True:
        time.sleep(60)
        check()
