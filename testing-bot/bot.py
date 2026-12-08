"""Sandbox-only Telegram bot; never collects credentials or payments."""
import json
import logging
import os
import sys
import time
from urllib.request import Request, urlopen

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
PLANS = {"plan1": "Individual • 1 month", "plan3": "Individual • 3 months"}
HOME = "🏠 YouTube Premium Testing Bot\n\nTEST MODE — কোনো বাস্তব পেমেন্ট বা সাবস্ক্রিপশন নয়।"

def keyboard(rows):
    return {"inline_keyboard": [[{"text": label, "callback_data": key} for label, key in row] for row in rows]}

MENU = keyboard([[("▶ YouTube Premium", "plans")], [("📦 Order status", "status"), ("🟢 Bot status", "ping")], [("ℹ Help", "help")]])
PLAN_MENU = keyboard([[("1 Month", "plan1"), ("3 Months", "plan3")], [("« Back", "home")]])
BACK = keyboard([[("« Main menu", "home")]])

def route(action, user, orders):
    if action == "plans":
        return "🧪 একটি ডেমো প্ল্যান নির্বাচন করুন।", PLAN_MENU
    if action in PLANS:
        orders[user] = {"plan": PLANS[action], "status": "Pending (demo)"}
        return "🧾 Demo order\n" + PLANS[action] + "\nকোনো টাকা পাঠাবেন না।", keyboard([[("Simulate payment", "paid")], [("Cancel", "cancel")]])
    if action == "paid":
        order = orders.get(user)
        if order and order["status"] == "Pending (demo)":
            order["status"] = "Completed (simulated)"
            return "✅ Demo order completed.\nবাস্তবে কোনো সাবস্ক্রিপশন চালু হয়নি।", BACK
        return "No pending demo order.", BACK
    if action == "cancel":
        if user in orders and orders[user]["status"] == "Pending (demo)":
            orders[user]["status"] = "Cancelled (demo)"
            return "Demo order cancelled.", BACK
        return "No pending demo order.", BACK
    if action == "status":
        order = orders.get(user)
        return ("📦 " + order["plan"] + "\n" + order["status"] if order else "No demo order yet."), BACK
    if action == "ping":
        return "🟢 Bot responding — TEST MODE", BACK
    if action == "help":
        return "/start • /menu • /test • /status • /ping • /help\nকোনো Gmail, password, OTP বা payment পাঠাবেন না।", BACK
    return HOME, MENU

def api(token, method, **data):
    req = Request("https://api.telegram.org/bot" + token + "/" + method, data=json.dumps(data).encode(), headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=45) as response:
        result = json.load(response)
    if not result.get("ok"):
        raise RuntimeError("Telegram API request failed")
    return result["result"]

def run():
    token = os.getenv("BOT_TOKEN", "").strip()
    owner = os.getenv("TEST_USER_ID", "").strip()
    if not token:
        raise SystemExit("Set BOT_TOKEN.")
    if owner and not owner.isdecimal():
        raise SystemExit("TEST_USER_ID must be numeric.")
    orders = {}
    offset = 0
    commands = {"/start": "home", "/menu": "home", "/test": "plans", "/status": "status", "/ping": "ping", "/help": "help"}
    while True:
        try:
            updates = api(token, "getUpdates", offset=offset, timeout=25, allowed_updates=["message", "callback_query"])
            for update in updates:
                offset = update["update_id"] + 1
                callback = update.get("callback_query")
                msg = (callback.get("message") or {}) if callback else update.get("message", {})
                sender = (callback or msg).get("from", {}).get("id")
                chat = msg.get("chat", {})
                allowed = chat.get("type") == "private" and sender is not None and (not owner or str(sender) == owner)
                if callback:
                    api(token, "answerCallbackQuery", callback_query_id=callback["id"], text="Test mode" if allowed else "Access restricted")
                if not allowed:
                    continue
                raw = msg.get("text") or ""
                action = callback.get("data") if callback else commands.get(raw.split()[0].split("@")[0].lower()) if raw.strip() else None
                if action is None:
                    continue
                message, menu = route(action, sender, orders)
                api(token, "sendMessage", chat_id=chat["id"], text=message, reply_markup=menu)
        except Exception as exc:
            logging.warning("Polling/request error: %s; retrying", type(exc).__name__)
            time.sleep(5)

def self_test():
    orders = {}
    assert route("home", 1, orders)[1] == MENU
    assert route("plans", 1, orders)[1] == PLAN_MENU
    assert "No demo order" in route("status", 1, orders)[0]
    route("plan1", 1, orders)
    assert orders[1]["status"] == "Pending (demo)"
    assert "No pending" in route("paid", 2, orders)[0]
    route("paid", 1, orders)
    assert orders[1]["status"] == "Completed (simulated)"
    route("plan3", 1, orders)
    route("cancel", 1, orders)
    assert orders[1]["status"] == "Cancelled (demo)"
    print("7 sandbox assertions passed")

if __name__ == "__main__":
    self_test() if "--self-test" in sys.argv else run()
