import os
import time
import hmac
import hashlib
import requests
from flask import Flask

app = Flask(__name__)

# ===== CONFIG =====
API_KEY = os.getenv("BYBIT_API_KEY", "")
API_SECRET = os.getenv("BYBIT_API_SECRET", "")
BASE_URL = "https://api.bybit.eu"
CATEGORY = "spot"
SYMBOL = "PEPEUSDT"

# 【entity-Bybit¦canonical_name=Bybit】 max per order voor PEPE - hier cappen we op 95%
MAX_QTY_PEPE = 28011614538
TRADE_USDT = 20.0  # hoeveel USDT per trade, pas aan als je wilt

# ===== 【entity-BYBIT¦canonical_name=Bybit】 HELPERS =====
def sign(params, timestamp):
    param_str = f"{timestamp}{API_KEY}5000" + "&".join([f"{k}={v}" for k, v in sorted(params.items())])
    return hmac.new(API_SECRET.encode(), param_str.encode(), hashlib.sha256).hexdigest()

def get_price():
    url = f"{BASE_URL}/v5/market/tickers"
    r = requests.get(url, params={"category": CATEGORY, "symbol": SYMBOL}, timeout=10)
    data = r.json()
    return float(data["result"]["list"][0]["lastPrice"])

def get_spot_balance():
    # Saldo staat in Spot & Margin, dus accountType = SPOT
    timestamp = str(int(time.time() * 1000))
    params = {"accountType": "SPOT", "coin": "USDT"}
    headers = {
        "X-BAPI-API-KEY": API_KEY,
        "X-BAPI-TIMESTAMP": timestamp,
        "X-BAPI-RECV-WINDOW": "5000",
        "X-BAPI-SIGN": sign(params, timestamp)
    }
    r = requests.get(f"{BASE_URL}/v5/account/wallet-balance", params=params, headers=headers, timeout=10)
    data = r.json()
    try:
        coin = data["result"]["list"][0]["coin"][0]
        return float(coin["walletBalance"])
    except:
        print(f"Saldo fout: {data}")
        return 0.0

def place_order(qty):
    timestamp = str(int(time.time() * 1000))
    params = {
        "category": CATEGORY,
        "symbol": SYMBOL,
        "side": "Buy",
        "orderType": "Market",
        "qty": str(int(qty))
    }
    headers = {
        "X-BAPI-API-KEY": API_KEY,
        "X-BAPI-TIMESTAMP": timestamp,
        "X-BAPI-RECV-WINDOW": "5000",
        "X-BAPI-SIGN": sign(params, timestamp),
        "Content-Type": "application/json"
    }
    r = requests.post(f"{BASE_URL}/v5/order/create", json=params, headers=headers, timeout=10)
    print(f"Order response: {r.text}")
    return r.json()

# ===== TRADING LOGICA MET FIX =====
def run_trade():
    balance = get_spot_balance()
    print(f"Saldo: {balance} USDT")

    if balance < TRADE_USDT:
        print(f"Te weinig USDT ({balance}) - geen trade")
        return {"status": "te weinig saldo", "balance": balance}

    prijs = get_price()
    print(f"Prijs PEPE: {prijs}")

    # Bereken qty
    qty = TRADE_USDT / prijs
    print(f"Berekende qty: {qty}")

    # *** FIX: cap op max per order ***
    if qty > MAX_QTY_PEPE * 0.95:
        qty = MAX_QTY_PEPE * 0.95
        print(f"Qty gecapped op {qty} PEPE")

    qty = int(qty)  # PEPE heeft 0 decimalen

    result = place_order(qty)
    return result

# ===== FLASK ROUTES VOOR RENDER =====
@app.route("/")
def home():
    return "Pepebot-3 draait!"

@app.route("/trade")
def trade():
    return run_trade()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=10000)
