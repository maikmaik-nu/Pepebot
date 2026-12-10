import os
import time
import hmac
import hashlib
import json
import requests
from flask import Flask, request, jsonify

app = Flask(__name__)

# ===== CONFIG =====
API_KEY = os.environ.get("BYBIT_API_KEY", "")
API_SECRET = os.environ.get("BYBIT_API_SECRET", "")
BASE_URL = "https://api.bybit.com"
TRADE_AMOUNT = float(os.environ.get("TRADE_USDT", "20"))
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "pepe123")

STATE = {}

def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)

# ===== BYBIT HELPERS - V5 =====
def sign_v5(timestamp, recv_window, body_str=""):
    payload = timestamp + API_KEY + recv_window + body_str
    return hmac.new(API_SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()

def get_price(symbol):
    try:
        r = requests.get(f"{BASE_URL}/v5/market/tickers", params={"category": "spot", "symbol": symbol}, timeout=10)
        data = r.json()
        return float(data["result"]["list"][0]["lastPrice"])
    except Exception as e:
        log(f"PRICE FOUT {symbol}: {e}")
        return None

def get_balance(coin):
    try:
        ts = str(int(time.time() * 1000))
        recv = "5000"
        sig = sign_v5(ts, recv)
        headers = {
            "X-BAPI-API-KEY": API_KEY,
            "X-BAPI-TIMESTAMP": ts,
            "X-BAPI-RECV-WINDOW": recv,
            "X-BAPI-SIGN": sig
        }
        r = requests.get(f"{BASE_URL}/v5/account/wallet-balance", params={"accountType": "UNIFIED"}, headers=headers, timeout=10)
        data = r.json()
        coins = data["result"]["list"][0]["coin"]
        for c in coins:
            if c["coin"] == coin:
                return float(c["walletBalance"])
        return 0.0
    except Exception as e:
        log(f"BALANCE FOUT {coin}: {e}")
        return 0.0

def post(path, body):
    try:
        ts = str(int(time.time() * 1000))
        recv = "5000"
        body_str = json.dumps(body)
        sig = sign_v5(ts, recv, body_str)
        headers = {
            "X-BAPI-API-KEY": API_KEY,
            "X-BAPI-TIMESTAMP": ts,
            "X-BAPI-RECV-WINDOW": recv,
            "X-BAPI-SIGN": sig,
            "Content-Type": "application/json"
        }
        r = requests.post(f"{BASE_URL}{path}", headers=headers, data=body_str, timeout=10)
        return r.json()
    except Exception as e:
        log(f"POST FOUT {path}: {e}")
        return {"retMsg": str(e)}

def get_qty_step(symbol):
    try:
        r = requests.get(f"{BASE_URL}/v5/market/instruments-info", params={"category": "spot", "symbol": symbol}, timeout=10)
        info = r.json()["result"]["list"][0]["lotSizeFilter"]
        return float(info["qtyStep"]), float(info["minOrderQty"])
    except Exception as e:
        log(f"STEP FOUT {symbol}: {e}")
        return 1.0, 1.0

# ===== BUY / SELL =====
def place_buy(symbol):
    try:
        price = get_price(symbol)
        if not price:
            log(f"BUY {symbol}: geen prijs")
            return
        step, min_qty = get_qty_step(symbol)
        q = TRADE_AMOUNT / price
        if step >= 1:
            q = int(q)
        else:
            q = round(q - (q % step), 8)
        if q < min_qty:
            log(f"BUY {symbol}: qty {q} te klein, min {min_qty}")
            return
        log(f"BUY {symbol} qty={q} price={price}")
        res = post("/v5/order/create", {
            "category": "spot",
            "symbol": symbol,
            "side": "Buy",
            "orderType": "Market",
            "qty": str(q)
        })
        log(f"BUY RESULT {symbol}: {res}")
        if res.get("retCode") == 0:
            STATE[symbol] = "BUY"
    except Exception as e:
        log(f"BUY FOUT {symbol}: {e}")

def place_sell(symbol):
    try:
        base = symbol.replace("USDT", "").replace("USDC", "")
        bal = get_balance(base)
        if bal <= 0:
            log(f"SELL {symbol}: geen {base} saldo")
            return
        step, min_qty = get_qty_step(symbol)
        q = bal
        if step >= 1:
            q = int(q)
        else:
            q = round(q - (q % step), 8)
        if q < min_qty:
            log(f"SELL {symbol}: qty {q} te klein, min {min_qty} bal was {bal}")
            return
        log(f"SELL {symbol} qty={q} bal={bal}")
        res = post("/v5/order/create", {
            "category": "spot",
            "symbol": symbol,
            "side": "Sell",
            "orderType": "Market",
            "qty": str(q)
        })
        log(f"SELL RESULT {symbol}: {res}")
        if res.get("retCode") == 0:
            STATE[symbol] = "SELL"
    except Exception as e:
        log(f"SELL FOUT {symbol}: {e}")

# ===== WEBHOOK VAN TRADINGVIEW =====
@app.route("/", methods=["GET"])
def home():
    return "Pepebot-3 online", 200

@app.route("/webhook", methods=["POST"])
def webhook():
    try:
        data = request.get_json(force=True)
        log(f"WEBHOOK ONTVANGEN: {data}")
        if data.get("secret") != WEBHOOK_SECRET:
            log("WEBHOOK: verkeerde secret")
            return jsonify({"error": "wrong secret"}), 403
        symbol = data.get("symbol", "PEPEUSDC")
        action = str(data.get("action", "")).lower()
        if action == "buy":
            place_buy(symbol)
        elif action == "sell":
            place_sell(symbol)
        else:
            log(f"WEBHOOK: onbekende action {action}")
        return jsonify({"ok": True}), 200
    except Exception as e:
        log(f"WEBHOOK FOUT: {e}")
        return jsonify({"error": str(e)}), 500

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "10000"))
    app.run(host="0.0.0.0", port=port)
