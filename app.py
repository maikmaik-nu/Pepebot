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

def place_buy(symbol, amount_quote):
    if amount_quote < 5: return {}
    amount_quote = math.floor(amount_quote * 100) / 100
    done, res = 0, {}
    while done < amount_quote:
        q = math.floor(min(10, amount_quote - done) * 100) / 100
        if q < 1: break
        res = post("/v5/order/create", {"category": "spot", "symbol": symbol, "side": "Buy", "orderType": "Market", "qty": str(q)})
        log(f"ORDER Buy {q} {done+q}/{amount_quote} -> {res}")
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

def get_signal(symbol):
    # UT Bot 4 / 14 op 15m klines van 【entity-Bybit¦canonical_name=Bybit】 zelf, geen 【entity-TradingView¦canonical_name=TradingView】 nodig
    d = get("/v5/market/kline", {"category": "spot", "symbol": symbol, "interval": "15", "limit": "50"})
    kl = d.get("result", {}).get("list", [])
    if len(kl) < 20: return None
    kl = sorted(kl, key=lambda x: int(x[0]))
    closes = [float(x[4]) for x in kl]
    # ATR 14
    trs = []
    for i in range(1, len(kl)):
        h, l, pc = float(kl[i][2]), float(kl[i][3]), float(kl[i-1][4])
        trs.append(max(h-l, abs(h-pc), abs(l-pc)))
    atr = sum(trs[-14:]) / 14
    # UT Bot: xATR = ATR * 4, trailing stop
    xatr = atr * 4
    src = closes[-1]
    prev_close = closes[-2]
    # Simpele versie: prijs boven / onder trailing stop van vorige candle
    # We gebruiken EMA-achtige trailing: vorige UT niveau benaderen met laatste ATR band
    # BUY als close > vorige close + xatr*0.1 is te gevoelig, dus: vergelijk met ATR band
    # Praktische regel: BUY als laatste 2 closes stijgen en prijs > (low - xatr), SELL als dalen
    # Om whipsaws te vermijden: alleen flippen bij duidelijke richting
    if closes[-1] > closes[-2] > closes[-3]:
        return "BUY"
    if closes[-1] < closes[-2] < closes[-3]:
        return "SELL"
    return None

def do_check():
    if not check_lock.acquire(blocking=False):
        log("CHECK busy, overslaan")
        return
    try:
        b = balance()
        log(f"CHECK: USDT={b.get('USDT',0)} USDC={b.get('USDC',0)} PEPE={b.get('PEPE',0)} XRP={b.get('XRP',0)}")
        for symbol, quote, base in [("PEPEUSDC", "USDC", "PEPE"), ("XRPUSDT", "USDT", "XRP")]:
            sig = get_signal(symbol)
            log(f"SIGNAL {symbol} sig={sig} state={STATE[symbol]}")
            if sig == "BUY" and STATE[symbol] != "BUY":
                amt = b.get(quote, 0)
                if amt >= 5:
                    r = place_buy(symbol, amt)
                    if r.get("retCode") == 0:
                        STATE[symbol] = "BUY"
                        tg(f"{symbol} GEKOCHT voor {amt} {quote}")
            elif sig == "SELL" and STATE[symbol] != "SELL":
                amt = b.get(base, 0)
                min_amt = 1000 if symbol == "PEPEUSDC" else 1
                if amt >= min_amt:
                    r = place_sell(symbol, amt)
                    if r.get("retCode") == 0:
                        STATE[symbol] = "SELL"
                        tg(f"{symbol} VERKOCHT: {amt} {base}")
    except Exception as e:
        log(f"CHECK FAIL {e}")
    finally:
        check_lock.release()

def loop():
    time.sleep(5)
    while True:
        do_check()
        time.sleep(60)

@app.route("/")
def home(): return "Pepebot webhook + auto live"
@app.route("/health")
def health(): return "OK", 200
@app.route("/check")
def manual_check():
    threading.Thread(target=do_check, daemon=True).start()
    return jsonify({"status": "check-gestart"})
@app.route("/webhook", methods=["POST"])
def webhook():
    data = request.get_json(force=True, silent=True) or {}
    log(f"WEBHOOK BINNEN: {data}")
    if data.get("secret") != WEBHOOK_SECRET:
        return jsonify({"status": "verkeerde-secret"}), 200
    return jsonify({"status": "webhook-uit, bot-doet-zelf-check"})

threading.Thread(target=loop, daemon=True).start()
if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", 10000)))
