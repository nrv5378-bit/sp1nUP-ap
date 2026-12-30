import os, hmac, hashlib, json
from urllib.parse import parse_qsl
import requests
from flask import Flask, request, abort

TOKEN = os.environ["BOT_TOKEN"]
API = f"https://api.telegram.org/bot{TOKEN}"
WEBAPP_URL = "https://nrv5378-bit.github.io/sp1nUP-ap/"

app = Flask(__name__)

def tg(method, **data):
    return requests.post(f"{API}/{method}", json=data, timeout=10).json()

def invoice_data(n):
    return dict(
        title="Поповнення Sp1nUp",
        description=f"{n} зірок на баланс",
        payload=f"topup_{n}",
        currency="XTR",
        prices=[{"label": "Баланс", "amount": n}]
    )

def get_user(init_data):
    if not init_data:
        return None
    d = dict(parse_qsl(init_data))
    got = d.pop("hash", "")
    check = "\n".join(f"{k}={v}" for k, v in sorted(d.items()))
    key = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    good = hmac.new(key, check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(good.encode(), got.encode()):
        return None
    try:
        return json.loads(d["user"])
    except Exception:
        return None

@app.after_request
def cors(r):
    r.headers["Access-Control-Allow-Origin"] = "*"
    r.headers["Access-Control-Allow-Headers"] = "Content-Type"
    r.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS, GET"
    return r

@app.get("/")
def root():
    return {"ok": True, "bot": "@sp1nUP_bot"}

@app.get("/health")
def health():
    return {"ok": True}

@app.route("/invoice", methods=["POST", "OPTIONS"])
def invoice():
    if request.method == "OPTIONS":
        return "", 204
    data = request.get_json(force=True, silent=True) or {}
    n = data.get("amount")
    user = get_user(data.get("initData", ""))
    if not user:
        abort(403)
    if not isinstance(n, int) or not (1 <= n <= 100000):
        abort(400)
    res = tg("createInvoiceLink", **invoice_data(n))
    if not res.get("ok"):
        abort(500)
    return {"link": res["result"]}

@app.route("/send_invoice", methods=["POST", "OPTIONS"])
def send_invoice():
    if request.method == "OPTIONS":
        return "", 204
    data = request.get_json(force=True, silent=True) or {}
    n = data.get("amount")
    user = get_user(data.get("initData", ""))
    if not user:
        abort(403)
    if not isinstance(n, int) or not (1 <= n <= 100000):
        abort(400)
    chat_id = user["id"]
    res = tg("sendInvoice", chat_id=chat_id, **invoice_data(n))
    if not res.get("ok"):
        abort(500)
    return {"ok": True}

@app.post("/webhook")
def webhook():
    update = request.get_json() or {}

    # Pre-checkout
    if q := update.get("pre_checkout_query"):
        tg("answerPreCheckoutQuery", pre_checkout_query_id=q["id"], ok=True)
        return "ok"

    # /start
    msg = update.get("message") or {}
    if msg.get("text") == "/start":
        chat_id = msg["chat"]["id"]
        tg("sendMessage",
           chat_id=chat_id,
           text="🎰 <b>@sp1nUP</b> — ігри з подарунками та скинами 🎁\n\nВідкрий застосунок, щоб поповнити баланс",
           parse_mode="HTML",
           reply_markup={
               "inline_keyboard": [[{
                   "text": "Відкрити Sp1nUP",
                   "web_app": {"url": WEBAPP_URL}
               }]]
           })
        # Simple spinning animation via dice
        tg("sendDice", chat_id=chat_id, emoji="🎰")
        return "ok"

    return "ok"

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8000)))
