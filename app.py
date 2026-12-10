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
CHUNK_USDC = 10
CHUNK_USDT = 10
CHUNK_PEPE = 2500000
CHUNK_XRP = 100
check_lock = threading.Lock()

state = {
    "PEPEUSDC": {"trend": None, "trailing": None},
    "XRPUSDT": {"trend": None, "trailing": None},
}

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
        except Exception:
            pass

def balance():
    try:
        d = get("/v5/account/wallet-balance", {"accountType": "UNIFIED"})
        coins = d.get("result", {}).get("list", [{}])[0].get("coin", [])
        b = {c["coin"]: float(c.get("walletBalance", 0) or 0) for c in coins}
        return b
    except Exception as e:
        log(f"BALANCE FAIL UNIFIED {e}")
        return {"USDC": 0, "PEPE": 0, "USDT": 0, "XRP": 0}

def place_buy(symbol, amount_quote):
    if amount_quote <= 0:
        return {}
    done = 0
    res = {}
    amount_quote = math.floor(amount_quote * 100) / 100
    chunk = CHUNK_USDC if symbol == "PEPEUSDC" else CHUNK_USDT
    while done < amount_quote:
        q = math.floor(min(chunk, amount_quote - done) * 100) /
