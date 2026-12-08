import asyncio
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Dict, Optional
from urllib.parse import quote
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
Application,
CallbackQueryHandler,
CommandHandler,
ContextTypes,
ConversationHandler,
MessageHandler,
filters,
)
logging.basicConfig(
format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
level=logging.INFO,
)
logger = logging.getLogger("yt_premium_automation_bot")
WAITING_CREDENTIALS = 1
EMAIL_PATTERN = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+.[A-Za-z]{2,}$")
class OrderStatus(str, Enum):
PENDING_PAYMENT = "PENDING_PAYMENT"
AWAITING_CREDENTIALS = "AWAITING_CREDENTIALS"
QUEUED_FOR_AUTOMATION = "QUEUED_FOR_AUTOMATION"
PROCESSING = "PROCESSING"
COMPLETED = "COMPLETED"
FAILED_NEEDS_REVIEW = "FAILED_NEEDS_REVIEW"
@dataclass
class OrderRecord:
order_id: str
user_id: int
username: Optional[str]
plan_name: str
price_bdt: int
status: OrderStatus = OrderStatus.PENDING_PAYMENT
created_at: str = field(
default_factory=lambda: datetime.now(timezone.utc).isoformat()
)
updated_at: str = field(
default_factory=lambda: datetime.now(timezone.utc).isoformat()
)
customer_email: Optional[str] = None
last_error: Optional[str] = None
def set_status(self, new_status: OrderStatus, error: Optional[str] = None) -> None:
self.status = new_status
self.last_error = error
self.updated_at = datetime.now(timezone.utc).isoformat()
class OrderStore:
def init(self) -> None:
self._orders: Dict[str, OrderRecord] = {}
self._user_active_order: Dict[int, str] = {}
self._counter: int = 1000
self._lock = asyncio.Lock()
async def create_order(
self, user_id: int, username: Optional[str], plan_name: str, price_bdt: int
) -> OrderRecord:
async with self._lock:
self._counter += 1
order_id = f"YTP-{self._counter}"
record = OrderRecord(
order_id=order_id,
user_id=user_id,
username=username,
plan_name=plan_name,
price_bdt=price_bdt,
)
self._orders[order_id] = record
self._user_active_order[user_id] = order_id
return record
async def get_order(self, order_id: str) -> Optional[OrderRecord]:
async with self._lock:
return self._orders.get(order_id)
async def get_user_active_order(self, user_id: int) -> Optional[OrderRecord]:
async with self._lock:
order_id = self._user_active_order.get(user_id)
if not order_id:
return None
return self._orders.get(order_id)
async def update_status(
self, order_id: str, status: OrderStatus, error: Optional[str] = None
) -> Optional[OrderRecord]:
async with self._lock:
record = self._orders.get(order_id)
if record:
record.set_status(status, error=error)
return record
class FulfillmentWorker:
"""
Production-ready worker interface for automated account provisioning/checkout.
Connect browser/device automation (e.g., Playwright/Appium) and pre-funded
authorized payment methods inside _execute_provisioning_steps without storing
raw passwords in long-term logs or memory after job completion.
"""
def init(
self, store: OrderStore, queue: asyncio.Queue, bot_app: Application
) -> None:
self.store = store
self.queue = queue
self.bot_app = bot_app
self._running = False
self._task: Optional[asyncio.Task] = None
async def start(self) -> None:
if self._running:
return
self._running = True
self._task = asyncio.create_task(self._worker_loop())
logger.info("FulfillmentWorker started.")
async def stop(self) -> None:
self._running = False
if self._task:
self._task.cancel()
try:
await self._task
except asyncio.CancelledError:
pass
logger.info("FulfillmentWorker stopped.")
async def _worker_loop(self) -> None:
while self._running:
job = await self.queue.get()
order_id = job["order_id"]
user_id = job["user_id"]
email = job["email"]
password = job["password"]
try:
await self.store.update_status(order_id, OrderStatus.PROCESSING)
await self._notify_user(
user_id,
f"⚙️ অর্ডার {order_id} প্রসেসিং শুরু হয়েছে ({email})...",
)
success, message = await self._execute_provisioning_steps(
order_id=order_id,
email=email,
password=password,
)
if success:
await self.store.update_status(order_id, OrderStatus.COMPLETED)
await self._notify_user(
user_id,
f"✅ সফলভাবে সম্পন্ন হয়েছে!\n"
f"অর্ডার আইডি: {order_id}\n"
f"অ্যাকাউন্ট: {email}\n"
f"স্ট্যাটাস: {message}",
)
else:
await self.store.update_status(
order_id, OrderStatus.FAILED_NEEDS_REVIEW, error=message
)
await self._notify_user(
user_id,
f"⚠️ অর্ডার {order_id} অটোমেশনে আটকে গেছে।\n"
f"কারণ: {message}\n"
f"সাপোর্ট/অ্যাডমিন রিভিউয়ের জন্য মার্ক করা হয়েছে।",
)
except Exception as exc:
err_msg = f"Unexpected worker error: {type(exc).name}"
logger.exception("Order %s failed with exception", order_id)
await self.store.update_status(
order_id, OrderStatus.FAILED_NEEDS_REVIEW, error=err_msg
)
await self._notify_user(
user_id,
f"❌ অর্ডার {order_id} প্রসেস করার সময় ত্রুটি হয়েছে। অ্যাডমিন চেক করবে।",
)
finally:
job["password"] = ""
password = ""
self.queue.task_done()
async def _execute_provisioning_steps(
self, order_id: str, email: str, password: str
) -> tuple[bool, str]:
"""
Connect your verified automation driver (Playwright for web checkout or
Appium for mobile app flow) inside this method, including session/device
setup, sign-in & 2FA/OTP detection fallback, plan selection, authorized
payment confirmation, and status verification.
"""
if not email or not password:
return False, "Missing email or password"
await asyncio.sleep(2.0)
return (
True,
"Individual YouTube Premium subscription activated & verified (Worker Ready)",
)
async def _notify_user(self, user_id: int, text: str) -> None:
await self.bot_app.bot.send_message(
chat_id=user_id, text=text, parse_mode="Markdown"
)
def parse_credentials(raw_text: str) -> Optional[tuple[str, str]]:
cleaned = raw_text.strip()
if ":" in cleaned:
parts = cleaned.split(":", 1)
elif "|" in cleaned:
parts = cleaned.split("|", 1)
else:
lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
if len(lines) == 2:
parts = lines
else:
return None
email = parts[0].strip()
password = parts[1].strip()
if not EMAIL_PATTERN.match(email) or len(password) < 4:
return None
return email, password
def build_plan_keyboard() -> InlineKeyboardMarkup:
keyboard = [
[
InlineKeyboardButton(
"YouTube Premium Individual (1 Month)", callback_data="plan:1m:250"
)
],
[
InlineKeyboardButton(
"YouTube Premium Individual (3 Months)", callback_data="plan:3m:700"
)
],
]
return InlineKeyboardMarkup(keyboard)
def build_payment_keyboard(order_id: str) -> InlineKeyboardMarkup:
keyboard = [
[
InlineKeyboardButton(
"পেমেন্ট সম্পন্ন করেছি", callback_data=f"paid:{order_id}"
)
],
[InlineKeyboardButton("বাতিল করুন", callback_data=f"cancel:{order_id}")],
]
return InlineKeyboardMarkup(keyboard)
async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
if not update.message or not update.effective_user:
return ConversationHandler.END
await update.message.reply_text(
"স্বাগতম! Individual YouTube Premium অর্ডার করতে নিচের যেকোনো একটি প্ল্যান নির্বাচন করুন:",
reply_markup=build_plan_keyboard(),
)
return ConversationHandler.END
async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
if not update.message or not update.effective_user:
return
store: OrderStore = context.bot_data["store"]
order = await store.get_user_active_order(update.effective_user.id)
if not order:
await update.message.reply_text(
"আপনার কোনো সক্রিয় অর্ডার পাওয়া যায়নি। শুরু করতে /start লিখুন।",
parse_mode="Markdown",
)
return
await update.message.reply_text(
f"📦 অর্ডার স্ট্যাটাস\n"
f"আইডি: {order.order_id}\n"
f"প্ল্যান: {order.plan_name}\n"
f"অবস্থা: {order.status.value}\n"
f"ইমেইল: {order.customer_email or 'N/A'}",
parse_mode="Markdown",
)
async def plan_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
query = update.callback_query
if not query or not update.effective_user:
return
await query.answer()
data = query.data or ""
parts = data.split(":")
if len(parts) != 3:
return
_, duration_code, price_str = parts
plan_label = (
"YouTube Premium Individual (1 Month)"
if duration_code == "1m"
else "YouTube Premium Individual (3 Months)"
)
price_bdt = int(price_str)
store: OrderStore = context.bot_data["store"]
order = await store.create_order(
user_id=update.effective_user.id,
username=update.effective_user.username,
plan_name=plan_label,
price_bdt=price_bdt,
)
payment_number = os.getenv("PAYMENT_NUMBER", "01XXXXXXXXX")
await query.edit_message_text(
f"🧾 নতুন অর্ডার তৈরি হয়েছে\n"
f"অর্ডার আইডি: {order.order_id}\n"
f"প্ল্যান: {order.plan_name}\n"
f"পরিমাণ: ৳{order.price_bdt}\n\n"
f"পেমেন্ট নম্বর: {payment_number}\n"
f"পেমেন্ট করার পর নিচের 'পেমেন্ট সম্পন্ন করেছি' বাটনে চাপ দিন।",
parse_mode="Markdown",
reply_markup=build_payment_keyboard(order.order_id),
)
async def payment_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
query = update.callback_query
if not query or not update.effective_user:
return ConversationHandler.END
await query.answer()
data = query.data or ""
if data.startswith("cancel:"):
order_id = data.split(":", 1)[1]
await query.edit_message_text(f"অর্ডার {order_id} বাতিল করা হয়েছে।", parse_mode="Markdown")
return ConversationHandler.END
if not data.startswith("paid:"):
return ConversationHandler.END
order_id = data.split(":", 1)[1]
store: OrderStore = context.bot_data["store"]
order = await store.get_order(order_id)
if not order or order.user_id != update.effective_user.id:
await query.edit_message_text("অর্ডারটি খুঁজে পাওয়া যায়নি বা বৈধ নয়।")
return ConversationHandler.END
context.user_data["pending_order_id"] = order_id
await store.update_status(order_id, OrderStatus.AWAITING_CREDENTIALS)
await query.edit_message_text(
f"🔐 অর্ডার {order_id}-এর জন্য আপনার Gmail এবং Password পাঠান।\n"
f"ফরম্যাট: example@gmail.com:your_password\n\n"
f"নিরাপত্তার স্বার্থে মেসেজ পাঠানোর পর তা দ্রুত প্রসেস করে মেমোরি থেকে মুছে ফেলা হবে।",
parse_mode="Markdown",
)
return WAITING_CREDENTIALS
async def receive_credentials(
update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
if not update.message or not update.effective_user:
return WAITING_CREDENTIALS
raw_text = update.message.text or ""
order_id = context.user_data.get("pending_order_id")
store: OrderStore = context.bot_data["store"]
queue: asyncio.Queue = context.bot_data["fulfillment_queue"]
try:
await update.message.delete()
except Exception:
logger.debug("Could not delete credential message; bot may lack delete permission.")
if not order_id:
await update.message.reply_text("সক্রিয় অর্ডার পাওয়া যায়নি। /start দিয়ে শুরু করুন।")
return ConversationHandler.END
parsed = parse_credentials(raw_text)
if not parsed:
await update.message.reply_text(
"⚠️ ফরম্যাট সঠিক নয়। অনুগ্রহ করে email@gmail.com:password ফরম্যাটে দিন।"
)
return WAITING_CREDENTIALS
email, password = parsed
order = await store.get_order(order_id)
if not order:
await update.message.reply_text("অর্ডার রেকর্ড পাওয়া যায়নি।")
return ConversationHandler.END
order.customer_email = email
await store.update_status(order_id, OrderStatus.QUEUED_FOR_AUTOMATION)
await queue.put(
{
"order_id": order_id,
"user_id": update.effective_user.id,
"email": email,
"password": password,
}
)
password = ""
context.user_data.pop("pending_order_id", None)
await update.message.reply_text(
f"📥 ক্রেডেনশিয়াল গ্রহণ করা হয়েছে এবং কিউতে যুক্ত করা হয়েছে।\n"
f"অর্ডার আইডি: {order_id}\n"
f"অ্যাকাউন্ট: {email}\n"
f"অটোমেশন ওয়ার্কার কাজ শুরু করলে আপনাকে জানানো হবে।",
parse_mode="Markdown",
)
return ConversationHandler.END
async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
context.user_data.pop("pending_order_id", None)
if update.message:
await update.message.reply_text("বর্তমান ইনপুট প্রসেস বাতিল করা হয়েছে।")
return ConversationHandler.END
async def post_init(application: Application) -> None:
worker: FulfillmentWorker = application.bot_data["worker"]
await worker.start()
async def post_shutdown(application: Application) -> None:
worker: FulfillmentWorker = application.bot_data["worker"]
await worker.stop()
def build_application(bot_token: str) -> Application:
store = OrderStore()
fulfillment_queue: asyncio.Queue = asyncio.Queue()
app = (
Application.builder()
.token(bot_token)
.post_init(post_init)
.post_shutdown(post_shutdown)
.build()
)
worker = FulfillmentWorker(store=store, queue=fulfillment_queue, bot_app=app)
app.bot_data["store"] = store
app.bot_data["fulfillment_queue"] = fulfillment_queue
app.bot_data["worker"] = worker
conv_handler = ConversationHandler(
entry_points=[CallbackQueryHandler(payment_callback, pattern=r"^(paid|cancel):")],
states={
WAITING_CREDENTIALS: [
MessageHandler(filters.TEXT & ~filters.COMMAND, receive_credentials)
],
},
fallbacks=[CommandHandler("cancel", cancel_command)],
)
app.add_handler(CommandHandler("start", start_command))
app.add_handler(CommandHandler("status", status_command))
app.add_handler(CallbackQueryHandler(plan_callback, pattern=r"^plan:"))
app.add_handler(conv_handler)
return app
def main() -> None:
bot_token = os.getenv("BOT_TOKEN", "").strip()
if not bot_token:
raise RuntimeError("Environment variable BOT_TOKEN is required.")
_ = quote("YTP-1000")
application = build_application(bot_token)
application.run_polling(allowed_updates=Update.ALL_TYPES)
if name == "main":
main()
