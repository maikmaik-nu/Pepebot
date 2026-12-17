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
CHUNK_PEPE = 100000000
CHUNK_XRP = 10000
check_lock = threading.Lock()
_last_webhook = {}
def log(m): print(m, flush=True)
def sign_get(params, t):
    q = "&".join(f"{k}={v}" for k, v in sorted(params.items()))
    return hmac.new(API_SECRET.encode(), f"{t}{API_KEY}{RECV_WINDOW}{q}".encode(), hashlib.sha256).hexdigest()
def sign_post(body_str, t):
    return hmac.new(API_SECRET.encode(), f"{t}{API_KEY}{RECV_WINDOW}{body_str}".encode(), hashlib.sha256).hexdigest()
def get_public(path, params={}):
    try: return requests.get(BASE_URL + path, params=params, timeout=10).json()
    except Exception as e: log(f"PUBLIC GET FAIL {path} {e}"); return {}
def get(path, params={}):
    t = str(int(time.time() * 1000))
    h = {"X-BAPI-API-KEY": API_KEY, "X-BAPI-SIGN": sign_get(params, t), "X-BAPI-TIMESTAMP": t, "X-BAPI-RECV-WINDOW": RECV_WINDOW}
    try: return requests.get(BASE_URL + path, params=params, headers=h, timeout=10).json()
    except Exception as e: log(f"GET FAIL {path} {e}"); return {}
def post(path, body={}):
    t = str(int(time.time() * 1000))
    body_str = json.dumps(body, separators=(',', ':')) if body else ""
    h = {"X-BAPI-API-KEY": API_KEY, "X-BAPI-SIGN": sign_post(body_str, t), "X-BAPI-TIMESTAMP": t, "X-BAPI-RECV-WINDOW": RECV_WINDOW, "Content-Type": "application/json"}
    try: return requests.post(BASE_URL + path, data=body_str, headers=h, timeout=10).json()
    except Exception as e: log(f"POST FAIL {path} {e}"); return {"retCode": -1, "retMsg": str(e)}
def tg(m):
    log(f"TG: {m}")
    if TELEGRAM_TOKEN and TELEGRAM_CHAT_ID:
        try: requests.post(f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage", json={"chat_id": TELEGRAM_CHAT_ID, "text": m}, timeout=10)
        except Exception: pass
def balance():
    b = {"USDC": 0, "PEPE": 0, "USDT": 0, "XRP": 0}
    d = get("/v5/account/wallet-balance", {"accountType": "UNIFIED"})
    if d.get("retCode") != 0: log(f"BALANCE FAIL: {d.get('retMsg')}"); return b
    for item in d.get("result", {}).get("list", []):
        for c in item.get("coin", []):
            if c.get("coin") in b:
                try: b[c["coin"]] = float(c.get("walletBalance") or 0)
                except: pass
    log(f"BALANCE TOTAAL: {b}"); return b
def get_price(symbol):
    d = get_public("/v5/market/tickers", {"category": "spot", "symbol": symbol})
    lst = d.get("result", {}).get("list", [])
    if not lst: raise Exception(f"Geen prijs voor {symbol}: {d}")
    return float(lst[0]["lastPrice"])
def fmt_qty(q, step):
    if step >= 1: return str(int(round(q)))
    decimals = int(round(-math.log10(step))); return f"{round(q, decimals):.{decimals}f}"
def place_buy(symbol, amount_quote):
    if amount_quote < 5: return {"retCode": 2, "retMsg": "te-klein-dust"}
    usable_quote = math.floor(amount_quote * 0.995 * 100) / 100
    qty = f"{usable_quote:.2f}"
    log(f"BUY START {symbol} saldo={amount_quote} koop_voor={qty} quote")
    res = post("/v5/order/create", {"category": "spot", "symbol": symbol, "side": "Buy", "orderType": "Market", "qty": qty, "marketUnit": "quoteCoin"})
    log(f"ORDER Buy {symbol} voor {qty} -> {res}"); return res
def place_sell(symbol, amount_base):
    step = 1000 if symbol == "PEPEUSDC" else 0.1
    chunk = CHUNK_PEPE if symbol == "PEPEUSDC" else CHUNK_XRP
    try:
        price = get_price(symbol)
        if amount_base * price < 5: return {"retCode": 2, "retMsg": "te-klein-dust"}
    except Exception as e: log(f"SELL prijs check fail {e}")
    total = math.floor(amount_base / step) * step
    if total <= 0: return {"retCode": -1, "retMsg": "Te weinig base"}
    done = 0; res = {}
    log(f"SELL START {symbol} totaal_base={total}")
    while done < total:
        q = math.floor(min(chunk, total - done) / step) * step
        if q <= 0: break
        res = post("/v5/order/create", {"category": "spot", "symbol": symbol, "side": "Sell", "orderType": "Market", "qty": fmt_qty(q, step)})
        log(f"ORDER Sell {q} {done+q}/{total} -> {res}")
        if res.get("retCode") != 0: break
        done += q; time.sleep(0.5)
    return res
def loop():
    while True:
        try:
            b = balance(); log(f"CHECK: USDT={b['USDT']} USDC={b['USDC']} PEPE={b['PEPE']} XRP={b['XRP']}")
        except Exception as e: log(f"LOOP FAIL {e}")
        time.sleep(60)
@app.route("/")
def home(): return "Pepebot webhook live"
@app.route("/health")
def health(): return "OK", 200
@app.route("/status")
def status(): return jsonify({"balance": balance()})
@app.route("/testbuy")
def testbuy():
    if request.args.get("secret") != WEBHOOK_SECRET: return "verkeerde secret", 403
    with check_lock:
        r = place_buy("PEPEUSDC", 6)
    return jsonify(r)
@app.route("/testsell")
def testsell():
    if request.args.get("secret") != WEBHOOK_SECRET: return "verkeerde secret", 403
    with check_lock:
        b = balance(); r = place_sell("PEPEUSDC", b.get("PEPE", 0))
    return jsonify(r)
def parse_webhook():
    data = request.get_json(force=True, silent=True)
    if isinstance(data, dict) and data: return data
    raw = request.get_data(as_text=True) or ""
    if not raw: return {}
    try:
        j = json.loads(raw)
        if isinstance(j, dict): return j
    except: pass
    out = {}
    if "pepe123" in raw: out["secret"] = "pepe123"
    m = re.search(r'(PEPEUSDC|XRPUSDT|XRPUSDC|PEPE|XRP)', raw.upper())
    if m: out["symbol"] = {"PEPE": "PEPEUSDC", "XRP": "XRPUSDT"}.get(m.group(1), m.group(1))
    if "SELL" in raw.upper(): out["side"] = "SELL"
    elif "BUY" in raw.upper(): out["side"] = "BUY"
    return out
def do_trade(symbol, side):
    with check_lock:
        try:
            b = balance()
            if symbol == "PEPEUSDC" and side == "BUY":
                r = place_buy(symbol, b.get("USDC", 0)); tg(f"PEPE BUY: {r}")
            elif symbol == "PEPEUSDC" and side == "SELL":
                r = place_sell(symbol, b.get("PEPE", 0)); tg(f"PEPE SELL: {r}")
            elif symbol in ("XRPUSDT", "XRPUSDC") and side == "BUY":
                quote = b.get("USDT", 0) if symbol == "XRPUSDT" else b.get("USDC", 0)
                r = place_buy(symbol, quote); tg(f"XRP BUY: {r}")
            elif symbol in ("XRPUSDT", "XRPUSDC") and side == "SELL":
                r = place_sell(symbol, b.get("XRP", 0)); tg(f"XRP SELL: {r}")
            else: tg(f"ONBEKEND SIGNAAL: {symbol} {side}")
        except Exception as e: log(f"WEBHOOK FAIL {e}"); tg(f"WEBHOOK FAIL {e}")
@app.route("/webhook", methods=["POST"])
def webhook():
    data = parse_webhook()
    if "symbol" in data:
        s = str(data["symbol"]).upper().strip().replace(".P", "")
        if ":" in s: s = s.split(":")[-1]
        data["symbol"] = {"PEPE": "PEPEUSDC", "XRP": "XRPUSDT"}.get(s.replace("/", ""), s.replace("/", ""))
    if "side" in data: data["side"] = str(data["side"]).upper().strip()
    log(f"WEBHOOK BINNEN: {data}")
    if data.get("secret") != WEBHOOK_SECRET: return jsonify({"status": "verkeerde-secret"})
    symbol, side = data.get("symbol", ""), data.get("side", "")
    key = f"{symbol}-{side}"; now = time.time()
    if key in _last_webhook and now - _last_webhook[key] < 30: return jsonify({"status": "dubbel-genegeerd"})
    _last_webhook[key] = now
    threading.Thread(target=do_trade, args=(symbol, side), daemon=True).start()
    return jsonify({"status": "ok"})
threading.Thread(target=loop, daemon=True).start()
if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", 10000)))
