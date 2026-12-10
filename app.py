# ============================================================
# PEPEBOT-3 - FINAL - UT BOT 4/14 + RENTE OP RENTE
# Coins: PEPEUSDC + XRPUSDT
# ============================================================
import os, time, hmac, hashlib, json, requests, threading
from decimal import Decimal
from datetime import datetime, timezone
from flask import Flask, request, jsonify

app = Flask(__name__)

# ===== CONFIG =====
API_KEY = os.environ.get("【entity-BYBIT_API_KEY¦canonical_name=Bybit】", "")
API_SECRET = os.environ.get("BYBIT_API_SECRET", "")
BASE_URL = "https://api.bybit.com"
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "pepe123")

# UT BOT 4 / 14
UT_ATR_PERIOD = 14
UT_FACTOR = 4.0

# RENTE OP RENTE - per coin apart
BASE_AMOUNT = float(os.environ.get("TRADE_USDT", "20"))
COMPOUND_PCT = 0.8  # 80% van winst herinvesteren
MAX_TRADE_AMOUNT = 200.0
MIN_TRADE_AMOUNT = 10.0

# Risk
STOP_LOSS_PCT = 5.0
TAKE_PROFIT_PCT = 10.0
COOLDOWN_MINUTES = 15
CHECK_INTERVAL = 60
MAX_TRADES_PER_DAY = 10

WATCH_SYMBOLS = ["PEPEUSDC", "XRPUSDT"]
STATE_FILE = "bot_state.json"

def log(msg, level="INFO"):
    print(f"[{datetime.now(timezone.utc).strftime('%H:%M:%S')}] [{level}] {msg}", flush=True)

def load_state():
    try:
        if os.path.exists(STATE_FILE):
            with open(STATE_FILE) as f:
                return json.load(f)
    except Exception as e:
        log(f"STATE LOAD FOUT: {e}", "ERROR")
    return {
        "positions": {},
        "profit_per_coin": {"PEPEUSDC": 0.0, "XRPUSDT": 0.0},
        "trades_today": 0,
        "trades_date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "last_trade_time": {},
        "total_profit_usd": 0.0,
        "total_trades": 0, "wins": 0, "losses": 0,
        "last_prices": {}, "last_utbot": {},
        "bot_started": datetime.now(timezone.utc).isoformat(),
        "last_check": None
    }

def save_state():
    try:
        with open(STATE_FILE, "w") as f:
            json.dump(STATE, f, indent=2)
    except: pass

STATE = load_state()
today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
if STATE.get("trades_date") != today:
    STATE["trades_today"] = 0
    STATE["trades_date"] = today
    save_state()

log("==========================================")
log("PEPEBOT-3 GESTART - UT BOT 4/14 + COMPOUND")
log(f"COINS: {WATCH_SYMBOLS}")
log(f"BASE: {BASE_AMOUNT} COMPOUND: {COMPOUND_PCT*100}% MAX: {MAX_TRADE_AMOUNT}")
log("==========================================")

# ===== BYBIT =====
def sign_v5(ts, recv, body=""):
    return hmac.new(API_SECRET.encode(), (ts + API_KEY + recv + body).encode(), hashlib.sha256).hexdigest()

def bybit_get(path, params=None, auth=False):
    try:
        ts = str(int(time.time()*1000)); recv="5000"
        h = {}
        if auth:
            h = {"X-BAPI-API-KEY": API_KEY, "X-BAPI-TIMESTAMP": ts, "X-BAPI-RECV-WINDOW": recv, "X-BAPI-SIGN": sign_v5(ts, recv)}
        r = requests.get(f"{BASE_URL}{path}", params=params or {}, headers=h, timeout=15)
        return r.json()
    except Exception as e:
        log(f"GET FOUT {path}: {e}", "ERROR")
        return {"retCode": -1}

def bybit_post(path, body):
    try:
        ts = str(int(time.time()*1000)); recv="5000"; bs=json.dumps(body)
        h = {"X-BAPI-API-KEY": API_KEY, "X-BAPI-TIMESTAMP": ts, "X-BAPI-RECV-WINDOW": recv, "X-BAPI-SIGN": sign_v5(ts, recv, bs), "Content-Type": "application/json"}
        r = requests.post(f"{BASE_URL}{path}", headers=h, data=bs, timeout=15)
        return r.json()
    except Exception as e:
        log(f"POST FOUT {path}: {e}", "ERROR")
        return {"retCode": -1, "retMsg": str(e)}

def get_price(symbol):
    d = bybit_get("/v5/market/tickers", {"category":"spot","symbol":symbol})
    lst = d.get("result",{}).get("list",[])
    if not lst: return None
    p = float(lst[0]["lastPrice"]); STATE["last_prices"][symbol]=p; return p

def get_balance(coin):
    d = bybit_get("/v5/account/wallet-balance", {"accountType":"UNIFIED"}, auth=True)
    if d.get("retCode")!=0: return 0.0
    for c in d["result"]["list"][0]["coin"]:
        if c["coin"]==coin: return float(c["walletBalance"])
    return 0.0

def get_qty_step(symbol):
    try:
        d = bybit_get("/v5/market/instruments-info", {"category":"spot","symbol":symbol})
        info = d["result"]["list"][0]["lotSizeFilter"]
        return float(info["qtyStep"]), float(info["minOrderQty"]), float(info.get("minOrderAmt",0))
    except: return 1.0,1.0,0.0

def get_klines(symbol, limit=100):
    d = bybit_get("/v5/market/kline", {"category":"spot","symbol":symbol,"interval":"15","limit":limit})
    lst = list(reversed(d.get("result",{}).get("list",[])))
    closes=[float(x[4]) for x in lst]; highs=[float(x[2]) for x in lst]; lows=[float(x[3]) for x in lst]
    return closes, highs, lows

# ===== RENTE OP RENTE PER COIN =====
def get_trade_amount(symbol):
    profit = STATE.get("profit_per_coin",{}).get(symbol, 0.0)
    if profit <= 0:
        amount = BASE_AMOUNT
    else:
        amount = BASE_AMOUNT + (profit * COMPOUND_PCT)
    amount = min(max(amount, MIN_TRADE_AMOUNT), MAX_TRADE_AMOUNT)
    log(f"COMPOUND {symbol}: base={BASE_AMOUNT} winst={profit:.2f} -> trade={amount:.2f}")
    return amount

# ===== UT BOT 4 / 14 =====
def calc_atr(highs, lows, closes, period=14):
    if len(closes) < period+1: return None
    trs=[]
    for i in range(1,len(closes)):
        trs.append(max(highs[i]-lows[i], abs(highs[i]-closes[i-1]), abs(lows[i]-closes[i-1])))
    atr=sum(trs[:period])/period
    for tr in trs[period:]:
        atr=(atr*(period-1)+tr)/period
    return atr

def get_utbot_signal(symbol, price):
    closes, highs, lows = get_klines(symbol)
    if len(closes) < 30:
        log(f"UTBOT {symbol}: te weinig candles")
        return "HOLD", None, None
    atr = calc_atr(highs, lows, closes, UT_ATR_PERIOD)
    nLoss = UT_FACTOR * atr
    trailing = closes[-2] - nLoss
    trend = 1
    for i in range(1, len(closes)):
        c = closes[i]
        if trend == 1:
            trailing = max(trailing, c - nLoss)
            if c < trailing:
                trend = -1; trailing = c + nLoss
        else:
            trailing = min(trailing, c + nLoss)
            if c > trailing:
                trend = 1; trailing = c - nLoss
    STATE["last_utbot"][symbol] = {"atr": atr, "trailing": trailing, "trend": trend, "price": price}
    log(f"UTBOT {symbol} price={price} ATR={atr:.6f} trailing={trailing:.6f} trend={'UP' if trend==1 else 'DOWN'}")
    prev, curr = closes[-2], closes[-1]
    if prev <= trailing and curr > trailing and trend==1:
        return "BUY", atr, trailing
    if prev >= trailing and curr < trailing and trend==-1:
        return "SELL", atr, trailing
    if trend==1:
        return "BUY_TREND", atr, trailing
    return "HOLD", atr, trailing

# ===== HELPERS =====
def quantize(q, step):
    return float((Decimal(str(q)) // Decimal(str(step))) * Decimal(str(step)))
def get_quote(symbol): return "USDC" if symbol.endswith("USDC") else "USDT"
def get_base(symbol): return symbol.replace("USDT","").replace("USDC","")
def check_cooldown(symbol):
    last = STATE.get("last_trade_time",{}).get(symbol)
    if not last: return True
    diff = (datetime.now(timezone.utc)-datetime.fromisoformat(last)).total_seconds()/60
    return diff >= COOLDOWN_MINUTES

def place_buy(symbol, reason=""):
    log(f"=== BUY {symbol} reden={reason} ===")
    if STATE.get("trades_today",0) >= MAX_TRADES_PER_DAY:
        log(f"BUY {symbol}: daily limit", "WARN"); return False
    if not check_cooldown(symbol):
        log(f"BUY {symbol}: cooldown", "WARN"); return False
    if symbol in STATE.get("positions",{}) and STATE["positions"][symbol].get("open"):
        log(f"BUY {symbol}: al open", "WARN"); return False
    price = get_price(symbol)
    if not price: return False
    trade_amount = get_trade_amount(symbol)
    quote = get_quote(symbol); bal = get_balance(quote)
    log(f"BUY {symbol}: saldo {quote}={bal} nodig={trade_amount} prijs={price}")
    if bal < trade_amount:
        log(f"BUY {symbol}: te weinig {quote}", "ERROR"); return False
    step, min_qty, min_amt = get_qty_step(symbol)
    q = quantize(trade_amount/price, step)
    if q < min_qty or q*price < min_amt:
        log(f"BUY {symbol}: qty te klein {q}", "ERROR"); return False
    res = bybit_post("/v5/order/create", {"category":"spot","symbol":symbol,"side":"Buy","orderType":"Market","qty":str(q)})
    log(f"BUY RESULT {symbol}: {res}")
    if res.get("retCode")==0:
        STATE.setdefault("positions",{})[symbol]={"open":True,"entry_price":price,"qty":q,"entry_time":datetime.now(timezone.utc).isoformat(),"reason":reason,"trade_amount":trade_amount}
        STATE["trades_today"]+=1; STATE["total_trades"]+=1
        STATE.setdefault("last_trade_time",{})[symbol]=datetime.now(timezone.utc).isoformat()
        save_state(); return True
    return False

def place_sell(symbol, reason=""):
    log(f"=== SELL {symbol} reden={reason} ===")
    base = get_base(symbol); bal = get_balance(base)
    if bal <= 0:
        log(f"SELL {symbol}: geen {base}", "ERROR"); return False
    step, min_qty, min_amt = get_qty_step(symbol)
    q = quantize(bal, step)
    if q < min_qty:
        log(f"SELL {symbol}: qty te klein", "ERROR"); return False
    price = get_price(symbol)
    pos = STATE.get("positions",{}).get(symbol,{})
    entry = pos.get("entry_price", price)
    pnl_pct = ((price-entry)/entry*100) if entry and price else 0
    pnl_usd = (price-entry)*q if entry and price else 0
    log(f"SELL {symbol} qty={q} price={price} entry={entry} pnl={pnl_pct:.2f}% (${pnl_usd:.2f})")
    res = bybit_post("/v5/order/create", {"category":"spot","symbol":symbol,"side":"Sell","orderType":"Market","qty":str(q)})
    log(f"SELL RESULT {symbol}: {res}")
    if res.get("retCode")==0:
        if symbol in STATE.get("positions",{}):
            STATE["positions"][symbol]["open"]=False; STATE["positions"][symbol]["exit_price"]=price; STATE["positions"][symbol]["pnl_pct"]=pnl_pct; STATE["positions"][symbol]["pnl_usd"]=pnl_usd
        # RENTE OP RENTE: winst per coin bijwerken
        STATE.setdefault("profit_per_coin",{}).setdefault(symbol,0.0)
        STATE["profit_per_coin"][symbol] += pnl_usd
        STATE["total_profit_usd"] = STATE.get("total_profit_usd",0)+pnl_usd
        if pnl_usd>=0: STATE["wins"]=STATE.get("wins",0)+1
        else: STATE["losses"]=STATE.get("losses",0)+1
        STATE["trades_today"]+=1; STATE["total_trades"]+=1
        STATE.setdefault("last_trade_time",{})[symbol]=datetime.now(timezone.utc).isoformat()
        save_state(); return True
    return False

# ===== LOOP =====
def check_risk():
    for symbol, pos in list(STATE.get("positions",{}).items()):
        if not pos.get("open"): continue
        price = get_price(symbol)
        if not price: continue
        entry = pos.get("entry_price"); pnl = (price-entry)/entry*100
        log(f"RISK {symbol} entry={entry} nu={price} pnl={pnl:.2f}%")
        if pnl <= -STOP_LOSS_PCT:
            log(f"STOPLOSS {symbol} {pnl:.2f}%", "ERROR"); place_sell(symbol, "stoploss")
        elif pnl >= TAKE_PROFIT_PCT:
            log(f"TAKEPROFIT {symbol} {pnl:.2f}%"); place_sell(symbol, "takeprofit")

def loop_check():
    for symbol in WATCH_SYMBOLS:
        try:
            price = get_price(symbol)
            if not price: continue
            log(f"CHECK {symbol} price={price}")
            check_risk()
            signal, atr, trailing = get_utbot_signal(symbol, price)
            log(f"SIGNAL {symbol} = {signal}")
            if signal in ["BUY","BUY_TREND"]:
                place_buy(symbol, f"utbot 4/14")
            elif signal=="SELL":
                if symbol in STATE.get("positions",{}) and STATE["positions"][symbol].get("open"):
                    place_sell(symbol, "utbot 4/14")
            STATE["last_check"]=datetime.now(timezone.utc).isoformat(); save_state()
        except Exception as e:
            log(f"LOOP FOUT {symbol}: {e}", "ERROR")

def loop():
    log("LOOP GESTART")
    while True:
        try: loop_check()
        except Exception as e: log(f"LOOP CRASH: {e}", "ERROR")
        time.sleep(CHECK_INTERVAL)

threading.Thread(target=loop, daemon=True).start()

# ===== ROUTES =====
@app.route("/", methods=["GET"])
def home():
    log("HOME PING"); return "Pepebot-3 online - PEPE + XRP - UT Bot 4/14", 200

@app.route("/check", methods=["GET"])
def check():
    log("MANUAL /check"); loop_check()
    return jsonify({"ok":True,"prices":STATE.get("last_prices"),"utbot":STATE.get("last_utbot"),"positions":STATE.get("positions"),"profit_per_coin":STATE.get("profit_per_coin")}), 200

@app.route("/status", methods=["GET"])
def status():
    return jsonify({"positions":STATE.get("positions"),"profit_per_coin":STATE.get("profit_per_coin"),"total_profit":STATE.get("total_profit_usd"),"trades_today":STATE.get("trades_today"),"wins":STATE.get("wins"),"losses":STATE.get("losses"),"last_prices":STATE.get("last_prices"),"last_utbot":STATE.get("last_utbot")}), 200

@app.route("/webhook", methods=["POST"])
def webhook():
    try:
        data = request.get_json(force=True)
        log(f"WEBHOOK: {data}")
        if data.get("secret") != WEBHOOK_SECRET:
            return jsonify({"error":"wrong secret"}), 403
        symbol = data.get("symbol","PEPEUSDC"); action=str(data.get("action","")).lower()
        if action=="buy": ok=place_buy(symbol,"tradingview utbot")
        elif action=="sell": ok=place_sell(symbol,"tradingview utbot")
        else: return jsonify({"error":"unknown action"}), 400
        return jsonify({"ok":ok}), 200
    except Exception as e:
        log(f"WEBHOOK FOUT: {e}", "ERROR"); return jsonify({"error":str(e)}), 500

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT","10000")))
