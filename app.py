import os, time, threading, requests
from flask import Flask
from pybit.unified_trading import HTTP

app = Flask(__name__)

KEY = os.getenv("BYBIT_API_KEY")
SECRET = os.getenv("BYBIT_API_SECRET")
TG_TOKEN = os.getenv("TELEGRAM_TOKEN")
TG_CHAT = os.getenv("TELEGRAM_CHAT_ID")
SYMBOL = "PEPEUSDC"

session = HTTP(testnet=False, api_key=KEY, api_secret=SECRET, demo=False)
session.endpoint = "https://api.bybit.eu"
_started = False

def tg(msg):
    if not TG_TOKEN or not TG_CHAT:
        return
    try:
        requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                      json={"chat_id": TG_CHAT, "text": msg}, timeout=10)
    except Exception:
        pass

def get_klines(limit=200):
    r = session.get_kline(category="spot", symbol=SYMBOL, interval="15", limit=limit)
    lst = r["result"]["list"][::-1]
    closes = [float(x[4]) for x in lst]
    highs = [float(x[2]) for x in lst]
    lows = [float(x[3]) for x in lst]
    return closes, highs, lows

def get_live_price():
    r = session.get_tickers(category="spot", symbol=SYMBOL)
    return float(r["result"]["list"][0]["lastPrice"])

def utbot_stop(closes, highs, lows, key_value=4, atr_period=14):
    trs = []
    for i in range(1, len(closes)):
        tr = max(highs[i]-lows[i], abs(highs[i]-closes[i-1]), abs(lows[i]-closes[i-1]))
        trs.append(tr)
    atr_val = sum(trs[:atr_period]) / atr_period
    for tr in trs[atr_period:]:
        atr_val = (atr_val*(atr_period-1)+tr)/atr_period
    nloss = key_value * atr_val
    stop = closes[0]
    for i in range(1, len(closes)):
        c = closes[i]
        prev_stop = stop
        if c > prev_stop and closes[i-1] > prev_stop:
            stop = max(prev_stop, c - nloss)
        elif c < prev_stop and closes[i-1] < prev_stop:
            stop = min(prev_stop, c + nloss)
        elif c > prev_stop:
            stop = c - nloss
        else:
            stop = c + nloss
    return stop

def get_balances():
    r = session.get_wallet_balance(accountType="UNIFIED")
    coins = r["result"]["list"][0]["coin"]
    bal = {c["coin"]: float(c["walletBalance"]) for c in coins}
    return bal.get("USDC", 0), bal.get("PEPE", 0)

def buy():
    usdc, pepe = get_balances()
    if pepe > 0:
        return
    if usdc < 10:
        print(f"Te weinig USDC: {usdc}")
        return
    live = get_live_price()
    amount = usdc - 0.5
    qty = int(amount / live)
    # FIX: onder Bybit-max + afronden op 1000
    if qty > 27000000:
        qty = 27000000
    qty = (qty // 1000) * 1000
    print(f"ORDER Buy qty={qty} amount={amount} live={live}")
    try:
        res = session.place_order(category="spot", symbol=SYMBOL, side="Buy", orderType="Market", qty=str(qty))
        print("BUY OK", res)
        tg(f"PEPE GEKOCHT qty={qty} voor {amount:.2f} USDC prijs={live}")
    except Exception as e:
        print("BUY afgewezen", e)
        tg(f"BUY afgewezen: {e}")

def sell_all():
    usdc, pepe = get_balances()
    if pepe <= 0:
        return
    qty = int(pepe)
    qty = (qty // 1000) * 1000
    print(f"ORDER Sell qty={qty}")
    try:
        res = session.place_order(category="spot", symbol=SYMBOL, side="Sell", orderType="Market", qty=str(qty))
        print("SELL OK", res)
        tg(f"PEPE VERKOCHT qty={qty}")
    except Exception as e:
        print("SELL afgewezen", e)

def check():
    closes, highs, lows = get_klines()
    stop = utbot_stop(closes, highs, lows, 4, 14)
    live = get_live_price()
    buy_signal = live > stop
    sell_signal = live < stop
    usdc, pepe = get_balances()
    print(f"CHECK: USDC={usdc} PEPE={pepe} LIVE={live} UT_STOP={stop} BUY={buy_signal} SELL={sell_signal}")
    if buy_signal and pepe == 0:
        buy()
    elif sell_signal and pepe > 0:
        sell_all()

def bot_loop():
    while True:
        try:
            check()
        except Exception as e:
            print("Check fail", e)
        time.sleep(60)

if not _started:
    _started = True
    threading.Thread(target=bot_loop, daemon=True).start()

@app.route("/")
def home():
    return "Bot leeft"

@app.route("/ping")
def ping():
    return "pong"

@app.route("/test-key")
def test_key():
    try:
        usdc, pepe = get_balances()
        return {"status": "OK", "USDC": usdc, "PEPE": pepe}
    except Exception as e:
        return {"status": "ERROR", "error": str(e)}

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", 10000)))
