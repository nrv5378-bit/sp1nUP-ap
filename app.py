import os
import hmac
import hashlib
import json
import logging
import sqlite3
import time
from urllib.parse import parse_qsl

import requests
from flask import Flask, request, abort, jsonify

# ---------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------

TOKEN = os.environ["BOT_TOKEN"]
API = f"https://api.telegram.org/bot{TOKEN}"
WEBAPP_URL = "https://nrv5378-bit.github.io/sp1nUP-ap/"

DB_PATH = os.environ.get("DB_PATH", "sp1nup.db")
# Optional: set this environment variable and use the same value in setWebhook.
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "")

# Telegram Mini App initData is rejected if it is older than this many seconds.
INIT_DATA_MAX_AGE = 24 * 60 * 60

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = Flask(__name__)


# ---------------------------------------------------------------------
# Telegram API
# ---------------------------------------------------------------------

def tg(method, **data):
    """Call Telegram Bot API and return its JSON response."""
    try:
        response = requests.post(
            f"{API}/{method}",
            json=data,
            timeout=15,
        )
        response.raise_for_status()
        result = response.json()
        if not result.get("ok"):
            logger.error("Telegram API error in %s: %s", method, result)
        return result
    except (requests.RequestException, ValueError) as exc:
        logger.exception("Telegram API request failed (%s): %s", method, exc)
        return {"ok": False, "description": str(exc)}


def invoice_data(amount):
    return {
        "title": "Поповнення Sp1nUp",
        "description": f"{amount} зірок на баланс",
        "payload": f"topup_{amount}",
        "currency": "XTR",
        "prices": [{"label": "Баланс", "amount": amount}],
    }


# ---------------------------------------------------------------------
# Telegram Mini App authentication
# ---------------------------------------------------------------------

def get_user(init_data):
    """Validate Telegram Web App initData and return its user object."""
    if not init_data:
        return None

    try:
        data = dict(parse_qsl(init_data, keep_blank_values=True))
        received_hash = data.pop("hash", "")
        if not received_hash:
            return None

        check_string = "\n".join(
            f"{key}={value}" for key, value in sorted(data.items())
        )

        secret_key = hmac.new(
            b"WebAppData",
            TOKEN.encode(),
            hashlib.sha256,
        ).digest()

        calculated_hash = hmac.new(
            secret_key,
            check_string.encode(),
            hashlib.sha256,
        ).hexdigest()

        if not hmac.compare_digest(calculated_hash, received_hash):
            return None

        auth_date = int(data.get("auth_date", "0"))
        now = int(time.time())

        if auth_date <= 0 or now - auth_date > INIT_DATA_MAX_AGE:
            return None
        if auth_date > now + 60:
            return None

        user = json.loads(data["user"])
        return user if isinstance(user, dict) and user.get("id") else None

    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        return None


# ---------------------------------------------------------------------
# Database and payment processing
# ---------------------------------------------------------------------

def init_db():
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                balance INTEGER NOT NULL DEFAULT 0
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS payments (
                charge_id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                amount INTEGER NOT NULL,
                created_at INTEGER NOT NULL
            )
        """)


def payment_amount_from_payload(payload):
    if not isinstance(payload, str) or not payload.startswith("topup_"):
        return None

    try:
        amount = int(payload.split("_", 1)[1])
    except (ValueError, IndexError):
        return None

    if not 1 <= amount <= 100000:
        return None

    return amount


def process_payment(message):
    """Credit the internal balance once for each successful Telegram payment."""
    payment = message.get("successful_payment")
    if not payment:
        return False

    telegram_user = message.get("from") or {}
    user_id = telegram_user.get("id")
    charge_id = payment.get("telegram_payment_charge_id")
    paid_amount = payment.get("total_amount")
    currency = payment.get("currency")
    payload = payment.get("invoice_payload")

    expected_amount = payment_amount_from_payload(payload)

    if (
        not user_id
        or not charge_id
        or not isinstance(paid_amount, int)
        or currency != "XTR"
        or expected_amount is None
        or paid_amount != expected_amount
    ):
        logger.error("Invalid successful_payment update: %s", payment)
        return False

    # The charge_id primary key prevents the same payment being credited twice.
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.execute(
            """
            INSERT OR IGNORE INTO payments
                (charge_id, user_id, amount, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (charge_id, user_id, paid_amount, int(time.time())),
        )

        if cursor.rowcount == 0:
            logger.warning("Duplicate payment ignored: %s", charge_id)
            return True

        conn.execute(
            """
            INSERT INTO users (user_id, balance)
            VALUES (?, ?)
            ON CONFLICT(user_id)
            DO UPDATE SET balance = balance + excluded.balance
            """,
            (user_id, paid_amount),
        )

    chat_id = (message.get("chat") or {}).get("id", user_id)
    tg(
        "sendMessage",
        chat_id=chat_id,
        text=(
            "✅ Оплату отримано!\n\n"
            f"⭐ На баланс зараховано: {paid_amount} зірок."
        ),
    )
    logger.info("Credited %s Stars to user %s", paid_amount, user_id)
    return True


# ---------------------------------------------------------------------
# CORS
# ---------------------------------------------------------------------

@app.after_request
def cors(response):
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Headers"] = (
        "Content-Type, X-Telegram-Bot-Api-Secret-Token"
    )
    response.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS, GET"
    return response


# ---------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------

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

    data = request.get_json(silent=True) or {}
    amount = data.get("amount")
    user = get_user(data.get("initData", ""))

    if not user:
        abort(403, description="Invalid or expired Telegram initData")

    if isinstance(amount, bool) or not isinstance(amount, int):
        abort(400, description="Amount must be an integer")

    if not 1 <= amount <= 100000:
        abort(400, description="Amount must be between 1 and 100000")

    result = tg("createInvoiceLink", **invoice_data(amount))
    if not result.get("ok"):
        logger.error("createInvoiceLink failed: %s", result)
        abort(502, description="Telegram could not create the invoice")

    return jsonify({"link": result["result"]})


@app.route("/send_invoice", methods=["POST", "OPTIONS"])
def send_invoice():
    if request.method == "OPTIONS":
        return "", 204

    data = request.get_json(silent=True) or {}
    amount = data.get("amount")
    user = get_user(data.get("initData", ""))

    if not user:
        abort(403, description="Invalid or expired Telegram initData")

    if isinstance(amount, bool) or not isinstance(amount, int):
        abort(400, description="Amount must be an integer")

    if not 1 <= amount <= 100000:
        abort(400, description="Amount must be between 1 and 100000")

    result = tg(
        "sendInvoice",
        chat_id=user["id"],
        **invoice_data(amount),
    )
    if not result.get("ok"):
        logger.error("sendInvoice failed: %s", result)
        abort(502, description="Telegram could not send the invoice")

    return jsonify({"ok": True})


@app.post("/webhook")
def webhook():
    # If WEBHOOK_SECRET is configured, reject requests without the matching
    # Telegram webhook secret header.
    if WEBHOOK_SECRET:
        supplied_secret = request.headers.get(
            "X-Telegram-Bot-Api-Secret-Token", ""
        )
        if not hmac.compare_digest(supplied_secret, WEBHOOK_SECRET):
            abort(403)

    update = request.get_json(silent=True) or {}

    # 1. Confirm or reject the payment pre-checkout query.
    checkout = update.get("pre_checkout_query")
    if checkout:
        payload_amount = payment_amount_from_payload(
            checkout.get("invoice_payload")
        )
        valid = (
            checkout.get("currency") == "XTR"
            and payload_amount is not None
            and checkout.get("total_amount") == payload_amount
        )

        result = tg(
            "answerPreCheckoutQuery",
            pre_checkout_query_id=checkout["id"],
            ok=valid,
            **(
                {"error_message": "Некоректні дані платежу. Створіть рахунок ще раз."}
                if not valid
                else {}
            ),
        )

        if not result.get("ok"):
            logger.error("answerPreCheckoutQuery failed: %s", result)
            return "payment confirmation failed", 500

        return "ok", 200

    # 2. Credit balance after Telegram confirms successful payment.
    message = update.get("message") or {}
    if message.get("successful_payment"):
        if not process_payment(message):
            # Return 200 so Telegram does not retry an invalid payment update forever.
            logger.error("Could not process successful payment update")
        return "ok", 200

    # 3. /start command.
    if message.get("text") == "/start":
        chat_id = message["chat"]["id"]
        result = tg(
            "sendMessage",
            chat_id=chat_id,
            text=(
                "🎰 <b>@sp1nUP</b> — ігри з подарунками та скинами 🎁\n\n"
                "Відкрий застосунок, щоб поповнити баланс"
            ),
            parse_mode="HTML",
            reply_markup={
                "inline_keyboard": [[{
                    "text": "Відкрити Sp1nUP",
                    "web_app": {"url": WEBAPP_URL},
                }]]
            },
        )

        if not result.get("ok"):
            return "could not send start message", 500

        return "ok", 200

    return "ok", 200


# Create the database tables when the app starts.
init_db()


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 8000)),
    )
