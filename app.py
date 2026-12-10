import os
import time
import hmac
import hashlib
import json
import requests
from flask import Flask, request, jsonify
from threading import Thread

app = Flask(__name__)

# ===== CONFIG =====
API_KEY = os.environ.get("BYBIT_API_KEY", "")
API_SECRET = os.environ.get("BYBIT_API_SECRET", "")
BASE_URL = "https://api.bybit.com"
TRADE_USDT = float(os.environ.get("TRADE_USDT", "20"))
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "pepe123")

STATE = {}

def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)

# ===== BYBIT HELPERS =====
def sign(params):
    qs = "&".join(f"{k}={v}" for k, v in sorted(params.items()))
    sig = hmac.new(API_SECRET.encode(), qs.encode(), hashlib.sha256).hexdigest()
    return qs + f"&sign={sig}"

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
        params = {"api_key": API_KEY, "timestamp": ts, "recv_window": "5000", "accountType": "UNIFIED"}
        url = f"{BASE_URL}/v5/account/wallet-balance?{sign(params)}"
        r = requests.get(url, headers={"X-BAPI-API-KEY": API_KEY}, timeout=10)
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
        body["api_key"] = API_KEY
        body["timestamp"] = ts
        body["recv_window"] = "5000"
        qs = sign(body)
        url = f"{BASE_URL}{path}?{qs}"
        r = requests.post(url, headers={"X-BAPI-API-KEY": API_KEY}, timeout=10)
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
        q = TRADE_USDT / price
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
       
