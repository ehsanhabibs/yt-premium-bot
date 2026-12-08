import asyncio
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Dict, Optional
from playwright.async_api import (
Browser,
BrowserContext,
FrameLocator,
Page,
TimeoutError as PlaywrightTimeoutError,
async_playwright,
)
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
logger = logging.getLogger("yt_premium_full_automation")
WAITING_CREDENTIALS = 1
EMAIL_PATTERN = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+.[A-Za-z]{2,}$")
class OrderStatus(str, Enum):
PENDING_PAYMENT = "PENDING_PAYMENT"
AWAITING_CREDENTIALS = "AWAITING_CREDENTIALS"
QUEUED = "QUEUED"
LOGGING_IN = "LOGGING_IN"
PURCHASING = "PURCHASING"
VERIFYING = "VERIFYING"
COMPLETED = "COMPLETED"
NEEDS_2FA_OR_REVIEW = "NEEDS_2FA_OR_REVIEW"
FAILED = "FAILED"
@dataclass
class OrderRecord:
order_id: str
user_id: int
username: Optional[str]
plan_name: str
price_bdt: int
status: OrderStatus = OrderStatus.PENDING_PAYMENT
created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
updated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
customer_email: Optional[str] = None
verification_details: Optional[str] = None
last_error: Optional[str] = None
def set_status(
self,
new_status: OrderStatus,
error: Optional[str] = None,
details: Optional[str] = None,
) -> None:
self.status = new_status
if error is not None:
self.last_error = error
if details is not None:
self.verification_details = details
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
self,
order_id: str,
status: OrderStatus,
error: Optional[str] = None,
details: Optional[str] = None,
) -> Optional[OrderRecord]:
async with self._lock:
record = self._orders.get(order_id)
if record:
record.set_status(status, error=error, details=details)
return record
class YouTubePremiumActivator:
def init(self) -> None:
self.headless: bool = os.getenv("PLAYWRIGHT_HEADLESS", "true").lower() == "true"
self.proxy_server: str = os.getenv("PROXY_SERVER", "").strip()
self.proxy_username: str = os.getenv("PROXY_USERNAME", "").strip()
self.proxy_password: str = os.getenv("PROXY_PASSWORD", "").strip()
self.card_number: str = os.getenv("PAYMENT_CARD_NUMBER", "").strip()
self.card_expiry: str = os.getenv("PAYMENT_CARD_EXPIRY", "").strip()
self.card_cvc: str = os.getenv("PAYMENT_CARD_CVC", "").strip()
self.card_holder: str = os.getenv("PAYMENT_CARD_HOLDER", "").strip()
self.billing_country: str = os.getenv("PAYMENT_BILLING_COUNTRY", "").strip()
self.billing_postal: str = os.getenv("PAYMENT_BILLING_POSTAL", "").strip()
async def activate_and_verify(
self, order_id: str, email: str, password: str, on_stage
) -> tuple[bool, str]:
playwright = None
browser: Optional[Browser] = None
context: Optional[BrowserContext] = None
try:
playwright = await async_playwright().start()
launch_args = [
"--disable-blink-features=AutomationControlled",
"--no-sandbox",
"--disable-dev-shm-usage",
]
proxy_config = None
if self.proxy_server:
proxy_config = {"server": self.proxy_server}
if self.proxy_username and self.proxy_password:
proxy_config["username"] = self.proxy_username
proxy_config["password"] = self.proxy_password
browser = await playwright.chromium.launch(
headless=self.headless,
args=launch_args,
proxy=proxy_config,
)
context = await browser.new_context(
viewport={"width": 1366, "height": 768},
locale="en-US",
user_agent=(
"Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
"AppleWebKit/537.36 (KHTML, like Gecko) "
"Chrome/131.0.0.0 Safari/537.36"
),
)
page = await context.new_page()
page.set_default_timeout(30000)
await on_stage(OrderStatus.LOGGING_IN)
login_ok, login_msg = await self._login_google(page, email, password)
if not login_ok:
return False, login_msg
await on_stage(OrderStatus.VERIFYING)
already_active, existing_info = await self._verify_paid_membership(page)
if already_active:
return True, f"Already active: {existing_info}"
await on_stage(OrderStatus.PURCHASING)
purchase_ok, purchase_msg = await self._execute_checkout(page)
if not purchase_ok:
return False, purchase_msg
await on_stage(OrderStatus.VERIFYING)
verified, verify_info = await self._verify_paid_membership(page)
if verified:
return True, verify_info
return (
False,
f"Checkout submitted ({purchase_msg}) but paid_memberships page did not confirm active status yet.",
)
except PlaywrightTimeoutError:
return False, "Browser timed out waiting for page or payment frame."
except Exception as exc:
logger.exception("Activation error on order %s", order_id)
return False, f"Automation exception: {type(exc).name}"
finally:
if context:
await context.close()
if browser:
await browser.close()
if playwright:
await playwright.stop()
async def _login_google(
self, page: Page, email: str, password: str
) -> tuple[bool, str]:
await page.goto(
"https://accounts.google.com/signin/v2/identifier",
wait_until="domcontentloaded",
)
email_box = page.locator('input[type="email"]')
await email_box.wait_for(state="visible")
await email_box.fill(email)
await page.keyboard.press("Enter")
await page.wait_for_timeout(2500)
html = (await page.content()).lower()
if "couldn’t find your google account" in html or "couldn't find your google account" in html:
return False, "Google account email does not exist."
if "captcha" in html or "verify it's you" in html:
return False, "Captcha or identity verification challenge triggered."
pass_box = page.locator('input[type="password"]')
try:
await pass_box.wait_for(state="visible", timeout=15000)
except PlaywrightTimeoutError:
return False, "Password input did not appear (security block or captcha)."
await pass_box.fill(password)
await page.keyboard.press("Enter")
await page.wait_for_timeout(4500)
url_now = page.url.lower()
post_html = (await page.content()).lower()
if "wrong password" in post_html:
return False, "Incorrect Google password."
if (
"challenge" in url_now
or "2-step verification" in post_html
or "tap yes on your phone" in post_html
or "get a verification code" in post_html
):
return False, "2FA / Device approval required on customer Gmail."
return True, "Logged into Google account."
async def _execute_checkout(self, page: Page) -> tuple[bool, str]:
await page.goto("https://www.youtube.com/premium", wait_until="domcontentloaded")
await page.wait_for_timeout(3500)
cta_selectors = [
page.get_by_role(
"button", name=re.compile(r"(get youtube premium|try it free|buy|subscribe)", re.I)
).first,
page.locator("yt-button-renderer a, ytd-button-renderer a")
.filter(has_text=re.compile(r"(get youtube premium|try it free|buy|subscribe)", re.I))
.first,
]
clicked = False
for selector in cta_selectors:
try:
if await selector.is_visible(timeout=5000):
await selector.click()
clicked = True
break
except Exception:
continue
if not clicked:
return False, "YouTube Premium purchase button not visible (region/account restriction)."
await page.wait_for_timeout(4000)
individual_card = page.locator("text=/Individual/i").first
try:
if await individual_card.is_visible(timeout=4000):
await individual_card.click()
await page.wait_for_timeout(1500)
next_btn = page.get_by_role(
"button", name=re.compile(r"(next|continue|buy|confirm)", re.I)
).first
if await next_btn.is_visible(timeout=3000):
await next_btn.click()
await page.wait_for_timeout(4000)
except Exception:
pass
payment_frame = page.frame_locator(
"iframe[src*='payments.google.com'], iframe[name*='ucj']"
).first
await self._fill_card_if_prompted(payment_frame)
buy_btn = payment_frame.get_by_role(
"button", name=re.compile(r"(buy|subscribe|confirm|start trial)", re.I)
).first
try:
await buy_btn.wait_for(state="visible", timeout=20000)
except PlaywrightTimeoutError:
return (
False,
"Payment confirmation button did not appear (missing card details or unsupported region).",
)
await buy_btn.click()
await page.wait_for_timeout(8000)
after_html = (await page.content()).lower()
if "declined" in after_html or "correct this card" in after_html or "payment method was declined" in after_html:
return False, "Payment card was declined by Google Payments."
return True, "Purchase button submitted."
async def _fill_card_if_prompted(self, payment_frame: FrameLocator) -> None:
if not (self.card_number and self.card_expiry and self.card_cvc):
return
try:
add_card_trigger = payment_frame.locator(
"text=/Add credit or debit card/i"
).first
if await add_card_trigger.is_visible(timeout=3000):
await add_card_trigger.click()
await asyncio.sleep(2)
except Exception:
pass
try:
card_num_input = payment_frame.locator(
'input[name="cardnumber"], input[autocomplete="cc-number"], input[aria-label*="Card number" i]'
).first
if await card_num_input.is_visible(timeout=4000):
await card_num_input.fill(self.card_number)
exp_input = payment_frame.locator(
'input[name="cc-exp"], input[autocomplete="cc-exp"], input[aria-label*="MM/YY" i]'
).first
if await exp_input.is_visible(timeout=2000):
await exp_input.fill(self.card_expiry)
cvc_input = payment_frame.locator(
'input[name="cvc"], input[autocomplete="cc-csc"], input[aria-label*="CVC" i], input[aria-label*="Security code" i]'
).first
if await cvc_input.is_visible(timeout=2000):
await cvc_input.fill(self.card_cvc)
if self.card_holder:
name_input = payment_frame.locator(
'input[name="ccname"], input[autocomplete="cc-name"], input[aria-label*="Cardholder" i]'
).first
if await name_input.is_visible(timeout=1500):
await name_input.fill(self.card_holder)
if self.billing_postal:
zip_input = payment_frame.locator(
'input[name="postal"], input[autocomplete="postal-code"], input[aria-label*="Postal" i], input[aria-label*="ZIP" i]'
).first
if await zip_input.is_visible(timeout=1500):
await zip_input.fill(self.billing_postal)
save_btn = payment_frame.get_by_role(
"button", name=re.compile(r"(save|continue|next)", re.I)
).first
if await save_btn.is_visible(timeout=2000):
await save_btn.click()
await asyncio.sleep(4)
except Exception as exc:
logger.warning("Card form auto-fill skipped or partially filled: %s", type(exc).name)
async def _verify_paid_membership(self, page: Page) -> tuple[bool, str]:
await page.goto(
"https://www.youtube.com/paid_memberships",
wait_until="domcontentloaded",
)
await page.wait_for_timeout(4000)
body_text = await page.inner_text("body")
lower_body = body_text.lower()
active_markers = [
"manage membership",
"individual membership",
"next billing date",
"membership benefits",
"deactivate",
]
if any(marker in lower_body for marker in active_markers):
billing_match = re.search(
r"(next billing date|renews on|valid until)[:\s]+([^\n]+)",
body_text,
re.I,
)
billing_line = (
billing_match.group(0).strip()
if billing_match
else "Individual YouTube Premium Active"
)
return True, f"Verified on youtube.com/paid_memberships ({billing_line})"
return False, "No active membership found on youtube.com/paid_memberships"
class FulfillmentWorker:
def init(
self,
store: OrderStore,
queue: asyncio.Queue,
bot_app: Application,
activator: YouTubePremiumActivator,
) -> None:
self.store = store
self.queue = queue
self.bot_app = bot_app
self.activator = activator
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
async def update_stage(status: OrderStatus) -> None:
await self.store.update_status(order_id, status)
await self._send_msg(
user_id,
f"🔄 অর্ডার {order_id} স্ট্যাটাস: {status.value}",
)
try:
await self._send_msg(
user_id,
f"🚀 অর্ডার {order_id}-এর জন্য অ্যাক্টিভেশন প্রক্রিয়া শুরু হয়েছে ({email})...",
)
success, info = await self.activator.activate_and_verify(
order_id=order_id,
email=email,
password=password,
on_stage=update_stage,
)
if success:
await self.store.update_status(
order_id, OrderStatus.COMPLETED, details=info
)
await self._send_msg(
user_id,
f"✅ YouTube Premium অ্যাক্টিভেশন ও ভেরিফিকেশন সম্পন্ন!\n"
f"অর্ডার আইডি: {order_id}\n"
f"অ্যাকাউন্ট: {email}\n"
f"ভেরিফিকেশন: {info}",
)
else:
status = (
OrderStatus.NEEDS_2FA_OR_REVIEW
if "2fa" in info.lower() or "captcha" in info.lower()
else OrderStatus.FAILED
)
await self.store.update_status(order_id, status, error=info)
await self._send_msg(
user_id,
f"⚠️ অর্ডার {order_id} সম্পন্ন হয়নি।\n"
f"কারণ: {info}",
)
except Exception as exc:
logger.exception("Worker loop error for %s", order_id)
await self.store.update_status(
order_id, OrderStatus.FAILED, error=type(exc).name
)
await self._send_msg(
user_id,
f"❌ অর্ডার {order_id} প্রসেসে ত্রুটি হয়েছে।",
)
finally:
job["password"] = ""
password = ""
self.queue.task_done()
async def _send_msg(self, user_id: int, text: str) -> None:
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
return InlineKeyboardMarkup(
[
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
)
def build_payment_keyboard(order_id: str) -> InlineKeyboardMarkup:
return InlineKeyboardMarkup(
[
[
InlineKeyboardButton(
"পেমেন্ট সম্পন্ন করেছি", callback_data=f"paid:{order_id}"
)
],
[InlineKeyboardButton("বাতিল করুন", callback_data=f"cancel:{order_id}")],
]
)
async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
if not update.message:
return ConversationHandler.END
await update.message.reply_text(
"স্বাগতম! Individual YouTube Premium অর্ডার করতে নিচের প্ল্যান নির্বাচন করুন:",
reply_markup=build_plan_keyboard(),
)
return ConversationHandler.END
async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
if not update.message or not update.effective_user:
return
store: OrderStore = context.bot_data["store"]
order = await store.get_user_active_order(update.effective_user.id)
if not order:
await update.message.reply_text("কোনো সক্রিয় অর্ডার নেই। /start লিখুন।", parse_mode="Markdown")
return
await update.message.reply_text(
f"📦 অর্ডার স্ট্যাটাস\n"
f"আইডি: {order.order_id}\n"
f"প্ল্যান: {order.plan_name}\n"
f"অবস্থা: {order.status.value}\n"
f"ইমেইল: {order.customer_email or 'N/A'}\n"
f"ভেরিফিকেশন: {order.verification_details or 'N/A'}\n"
f"নোট: {order.last_error or 'N/A'}",
parse_mode="Markdown",
)
async def plan_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
query = update.callback_query
if not query or not update.effective_user:
return
await query.answer()
parts = (query.data or "").split(":")
if len(parts) != 3:
return
_, code, price_str = parts
plan_label = (
"YouTube Premium Individual (1 Month)"
if code == "1m"
else "YouTube Premium Individual (3 Months)"
)
store: OrderStore = context.bot_data["store"]
order = await store.create_order(
user_id=update.effective_user.id,
username=update.effective_user.username,
plan_name=plan_label,
price_bdt=int(price_str),
)
payment_number = os.getenv("PAYMENT_NUMBER", "01XXXXXXXXX")
await query.edit_message_text(
f"🧾 নতুন অর্ডার তৈরি হয়েছে\n"
f"অর্ডার আইডি: {order.order_id}\n"
f"প্ল্যান: {order.plan_name}\n"
f"পরিমাণ: ৳{order.price_bdt}\n\n"
f"পেমেন্ট নম্বর: {payment_number}\n"
f"পেমেন্ট শেষে 'পেমেন্ট সম্পন্ন করেছি' বাটনে চাপ দিন।",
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
await query.edit_message_text("অর্ডার খুঁজে পাওয়া যায়নি।")
return ConversationHandler.END
context.user_data["pending_order_id"] = order_id
await store.update_status(order_id, OrderStatus.AWAITING_CREDENTIALS)
await query.edit_message_text(
f"🔐 অর্ডার {order_id}-এর জন্য আপনার Gmail এবং Password দিন।\n"
f"ফরম্যাট: example@gmail.com:your_password",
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
pass
if not order_id:
await update.message.reply_text("সক্রিয় অর্ডার নেই। /start লিখুন।", parse_mode="Markdown")
return ConversationHandler.END
parsed = parse_credentials(raw_text)
if not parsed:
await update.message.reply_text(
"⚠️ ফরম্যাট সঠিক নয়। email@gmail.com:password ফরম্যাটে দিন।"
)
return WAITING_CREDENTIALS
email, password = parsed
order = await store.get_order(order_id)
if not order:
await update.message.reply_text("অর্ডার রেকর্ড পাওয়া যায়নি।")
return ConversationHandler.END
order.customer_email = email
await store.update_status(order_id, OrderStatus.QUEUED)
await queue.put(
{
"order_id": o
{"type": "complete", "subject": "Complete Working YouTube Premium Telegram Bot with Playwright Activation, Card Binding & Membership Verification", "technical_name": "End-to-End Playwright Google Login, Payment Card Entry & YouTube Paid Memberships Verifier", "platform": "Python / Telegram Bot API / Playwl look
import asyncio
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Dict, Optional
from playwright.async_api import (
Browser,
BrowserContext,
FrameLocator,
Page,
TimeoutError as PlaywrightTimeoutError,
async_playwright,
)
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
logger = logging.getLogger("yt_premium_full_automation")
WAITING_CREDENTIALS = 1
EMAIL_PATTERN = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+.[A-Za-z]{2,}$")
class OrderStatus(str, Enum):
PENDING_PAYMENT = "PENDING_PAYMENT"
AWAITING_CREDENTIALS = "AWAITING_CREDENTIALS"
QUEUED = "QUEUED"
LOGGING_IN = "LOGGING_IN"
PURCHASING = "PURCHASING"
VERIFYING = "VERIFYING"
COMPLETED = "COMPLETED"
NEEDS_2FA_OR_REVIEW = "NEEDS_2FA_OR_REVIEW"
FAILED = "FAILED"
@dataclass
class OrderRecord:
order_id: str
user_id: int
username: Optional[str]
plan_name: str
price_bdt: int
status: OrderStatus = OrderStatus.PENDING_PAYMENT
created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
updated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
customer_email: Optional[str] = None
verification_details: Optional[str] = None
last_error: Optional[str] = None
def set_status(
self,
new_status: OrderStatus,
error: Optional[str] = None,
details: Optional[str] = None,
) -> None:
self.status = new_status
if error is not None:
self.last_error = error
if details is not None:
self.verification_details = details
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
self,
order_id: str,
status: OrderStatus,
error: Optional[str] = None,
details: Optional[str] = None,
) -> Optional[OrderRecord]:
async with self._lock:
record = self._orders.get(order_id)
if record:
record.set_status(status, error=error, details=details)
return record
class YouTubePremiumActivator:
def init(self) -> None:
self.headless: bool = os.getenv("PLAYWRIGHT_HEADLESS", "true").lower() == "true"
self.proxy_server: str = os.getenv("PROXY_SERVER", "").strip()
self.proxy_username: str = os.getenv("PROXY_USERNAME", "").strip()
self.proxy_password: str = os.getenv("PROXY_PASSWORD", "").strip()
self.card_number: str = os.getenv("PAYMENT_CARD_NUMBER", "").strip()
self.card_expiry: str = os.getenv("PAYMENT_CARD_EXPIRY", "").strip()
self.card_cvc: str = os.getenv("PAYMENT_CARD_CVC", "").strip()
self.card_holder: str = os.getenv("PAYMENT_CARD_HOLDER", "").strip()
self.billing_country: str = os.getenv("PAYMENT_BILLING_COUNTRY", "").strip()
self.billing_postal: str = os.getenv("PAYMENT_BILLING_POSTAL", "").strip()
async def activate_and_verify(
self, order_id: str, email: str, password: str, on_stage
) -> tuple[bool, str]:
playwright = None
browser: Optional[Browser] = None
context: Optional[BrowserContext] = None
try:
playwright = await async_playwright().start()
launch_args = [
"--disable-blink-features=AutomationControlled",
"--no-sandbox",
"--disable-dev-shm-usage",
]
proxy_config = None
if self.proxy_server:
proxy_config = {"server": self.proxy_server}
if self.proxy_username and self.proxy_password:
proxy_config["username"] = self.proxy_username
proxy_config["password"] = self.proxy_password
browser = await playwright.chromium.launch(
headless=self.headless,
args=launch_args,
proxy=proxy_config,
)
context = await browser.new_context(
viewport={"width": 1366, "height": 768},
locale="en-US",
user_agent=(
"Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
"AppleWebKit/537.36 (KHTML, like Gecko) "
"Chrome/131.0.0.0 Safari/537.36"
),
)
page = await context.new_page()
page.set_default_timeout(30000)
await on_stage(OrderStatus.LOGGING_IN)
login_ok, login_msg = await self._login_google(page, email, password)
if not login_ok:
return False, login_msg
await on_stage(OrderStatus.VERIFYING)
already_active, existing_info = await self._verify_paid_membership(page)
if already_active:
return True, f"Already active: {existing_info}"
await on_stage(OrderStatus.PURCHASING)
purchase_ok, purchase_msg = await self._execute_checkout(page)
if not purchase_ok:
return False, purchase_msg
await on_stage(OrderStatus.VERIFYING)
verified, verify_info = await self._verify_paid_membership(page)
if verified:
return True, verify_info
return (
False,
f"Checkout submitted ({purchase_msg}) but paid_memberships page did not confirm active status yet.",
)
except PlaywrightTimeoutError:
return False, "Browser timed out waiting for page or payment frame."
except Exception as exc:
logger.exception("Activation error on order %s", order_id)
return False, f"Automation exception: {type(exc).name}"
finally:
if context:
await context.close()
if browser:
await browser.close()
if playwright:
await playwright.stop()
async def _login_google(
self, page: Page, email: str, password: str
) -> tuple[bool, str]:
await page.goto(
"https://accounts.google.com/signin/v2/identifier",
wait_until="domcontentloaded",
)
email_box = page.locator('input[type="email"]')
await email_box.wait_for(state="visible")
await email_box.fill(email)
await page.keyboard.press("Enter")
await page.wait_for_timeout(2500)
html = (await page.content()).lower()
if "couldn’t find your google account" in html or "couldn't find your google account" in html:
return False, "Google account email does not exist."
if "captcha" in html or "verify it's you" in html:
return False, "Captcha or identity verification challenge triggered."
pass_box = page.locator('input[type="password"]')
try:
await pass_box.wait_for(state="visible", timeout=15000)
except PlaywrightTimeoutError:
return False, "Password input did not appear (security block or captcha)."
await pass_box.fill(password)
await page.keyboard.press("Enter")
await page.wait_for_timeout(4500)
url_now = page.url.lower()
post_html = (await page.content()).lower()
if "wrong password" in post_html:
return False, "Incorrect Google password."
if (
"challenge" in url_now
or "2-step verification" in post_html
or "tap yes on your phone" in post_html
or "get a verification code" in post_html
):
return False, "2FA / Device approval required on customer Gmail."
return True, "Logged into Google account."
async def _execute_checkout(self, page: Page) -> tuple[bool, str]:
await page.goto("https://www.youtube.com/premium", wait_until="domcontentloaded")
await page.wait_for_timeout(3500)
cta_selectors = [
page.get_by_role(
"button", name=re.compile(r"(get youtube premium|try it free|buy|subscribe)", re.I)
).first,
page.locator("yt-button-renderer a, ytd-button-renderer a")
.filter(has_text=re.compile(r"(get youtube premium|try it free|buy|subscribe)", re.I))
.first,
]
clicked = False
for selector in cta_selectors:
try:
if await selector.is_visible(timeout=5000):
await selector.click()
clicked = True
break
except Exception:
continue
if not clicked:
return False, "YouTube Premium purchase button not visible (region/account restriction)."
await page.wait_for_timeout(4000)
individual_card = page.locator("text=/Individual/i").first
try:
if await individual_card.is_visible(timeout=4000):
await individual_card.click()
await page.wait_for_timeout(1500)
next_btn = page.get_by_role(
"button", name=re.compile(r"(next|continue|buy|confirm)", re.I)
).first
if await next_btn.is_visible(timeout=3000):
await next_btn.click()
await page.wait_for_timeout(4000)
except Exception:
pass
payment_frame = page.frame_locator(
"iframe[src*='payments.google.com'], iframe[name*='ucj']"
).first
await self._fill_card_if_prompted(payment_frame)
buy_btn = payment_frame.get_by_role(
"button", name=re.compile(r"(buy|subscribe|confirm|start trial)", re.I)
).first
try:
await buy_btn.wait_for(state="visible", timeout=20000)
except PlaywrightTimeoutError:
return (
False,
"Payment confirmation button did not appear (missing card details or unsupported region).",
)
await buy_btn.click()
await page.wait_for_timeout(8000)
after_html = (await page.content()).lower()
if "declined" in after_html or "correct this card" in after_html or "payment method was declined" in after_html:
return False, "Payment card was declined by Google Payments."
return True, "Purchase button submitted."
async def _fill_card_if_prompted(self, payment_frame: FrameLocator) -> None:
if not (self.card_number and self.card_expiry and self.card_cvc):
return
try:
add_card_trigger = payment_frame.locator(
"text=/Add credit or debit card/i"
).first
if await add_card_trigger.is_visible(timeout=3000):
await add_card_trigger.click()
await asyncio.sleep(2)
except Exception:
pass
try:
card_num_input = payment_frame.locator(
'input[name="cardnumber"], input[autocomplete="cc-number"], input[aria-label*="Card number" i]'
).first
if await card_num_input.is_visible(timeout=4000):
await card_num_input.fill(self.card_number)
exp_input = payment_frame.locator(
'input[name="cc-exp"], input[autocomplete="cc-exp"], input[aria-label*="MM/YY" i]'
).first
if await exp_input.is_visible(timeout=2000):
await exp_input.fill(self.card_expiry)
cvc_input = payment_frame.locator(
'input[name="cvc"], input[autocomplete="cc-csc"], input[aria-label*="CVC" i], input[aria-label*="Security code" i]'
).first
if await cvc_input.is_visible(timeout=2000):
await cvc_input.fill(self.card_cvc)
if self.card_holder:
name_input = payment_frame.locator(
'input[name="ccname"], input[autocomplete="cc-name"], input[aria-label*="Cardholder" i]'
).first
if await name_input.is_visible(timeout=1500):
await name_input.fill(self.card_holder)
if self.billing_postal:
zip_input = payment_frame.locator(
'input[name="postal"], input[autocomplete="postal-code"], input[aria-label*="Postal" i], input[aria-label*="ZIP" i]'
).first
if await zip_input.is_visible(timeout=1500):
await zip_input.fill(self.billing_postal)
save_btn = payment_frame.get_by_role(
"button", name=re.compile(r"(save|continue|next)", re.I)
).first
if await save_btn.is_visible(timeout=2000):
await save_btn.click()
await asyncio.sleep(4)
except Exception as exc:
logger.warning("Card form auto-fill skipped or partially filled: %s", type(exc).name)
async def _verify_paid_membership(self, page: Page) -> tuple[bool, str]:
await page.goto(
"https://www.youtube.com/paid_memberships",
wait_until="domcontentloaded",
)
await page.wait_for_timeout(4000)
body_text = await page.inner_text("body")
lower_body = body_text.lower()
active_markers = [
"manage membership",
"individual membership",
"next billing date",
"membership benefits",
"deactivate",
]
if any(marker in lower_body for marker in active_markers):
billing_match = re.search(
r"(next billing date|renews on|valid until)[:\s]+([^\n]+)",
body_text,
re.I,
)
billing_line = (
billing_match.group(0).strip()
if billing_match
else "Individual YouTube Premium Active"
)
return True, f"Verified on youtube.com/paid_memberships ({billing_line})"
return False, "No active membership found on youtube.com/paid_memberships"
class FulfillmentWorker:
def init(
self,
store: OrderStore,
queue: asyncio.Queue,
bot_app: Application,
activator: YouTubePremiumActivator,
) -> None:
self.store = store
self.queue = queue
self.bot_app = bot_app
self.activator = activator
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
async def update_stage(status: OrderStatus) -> None:
await self.store.update_status(order_id, status)
await self._send_msg(
user_id,
f"🔄 অর্ডার {order_id} স্ট্যাটাস: {status.value}",
)
try:
await self._send_msg(
user_id,
f"🚀 অর্ডার {order_id}-এর জন্য অ্যাক্টিভেশন প্রক্রিয়া শুরু হয়েছে ({email})...",
)
success, info = await self.activator.activate_and_verify(
order_id=order_id,
email=email,
password=password,
on_stage=update_stage,
)
if success:
await self.store.update_status(
order_id, OrderStatus.COMPLETED, details=info
)
await self._send_msg(
user_id,
f"✅ YouTube Premium অ্যাক্টিভেশন ও ভেরিফিকেশন সম্পন্ন!\n"
f"অর্ডার আইডি: {order_id}\n"
f"অ্যাকাউন্ট: {email}\n"
f"ভেরিফিকেশন: {info}",
)
else:
status = (
OrderStatus.NEEDS_2FA_OR_REVIEW
if "2fa" in info.lower() or "captcha" in info.lower()
else OrderStatus.FAILED
)
await self.store.update_status(order_id, status, error=info)
await self._send_msg(
user_id,
f"⚠️ অর্ডার {order_id} সম্পন্ন হয়নি।\n"
f"কারণ: {info}",
)
except Exception as exc:
logger.exception("Worker loop error for %s", order_id)
await self.store.update_status(
order_id, OrderStatus.FAILED, error=type(exc).name
)
await self._send_msg(
user_id,
f"❌ অর্ডার {order_id} প্রসেসে ত্রুটি হয়েছে।",
)
finally:
job["password"] = ""
password = ""
self.queue.task_done()
async def _send_msg(self, user_id: int, text: str) -> None:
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
return InlineKeyboardMarkup(
[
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
)
def build_payment_keyboard(order_id: str) -> InlineKeyboardMarkup:
return InlineKeyboardMarkup(
[
[
InlineKeyboardButton(
"পেমেন্ট সম্পন্ন করেছি", callback_data=f"paid:{order_id}"
)
],
[InlineKeyboardButton("বাতিল করুন", callback_data=f"cancel:{order_id}")],
]
)
async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
if not update.message:
return ConversationHandler.END
await update.message.reply_text(
"স্বাগতম! Individual YouTube Premium অর্ডার করতে নিচের প্ল্যান নির্বাচন করুন:",
reply_markup=build_plan_keyboard(),
)
return ConversationHandler.END
async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
if not update.message or not update.effective_user:
return
store: OrderStore = context.bot_data["store"]
order = await store.get_user_active_order(update.effective_user.id)
if not order:
await update.message.reply_text("কোনো সক্রিয় অর্ডার নেই। /start লিখুন।", parse_mode="Markdown")
return
await update.message.reply_text(
f"📦 অর্ডার স্ট্যাটাস\n"
f"আইডি: {order.order_id}\n"
f"প্ল্যান: {order.plan_name}\n"
f"অবস্থা: {order.status.value}\n"
f"ইমেইল: {order.customer_email or 'N/A'}\n"
f"ভেরিফিকেশন: {order.verification_details or 'N/A'}\n"
f"নোট: {order.last_error or 'N/A'}",
parse_mode="Markdown",
)
async def plan_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
query = update.callback_query
if not query or not update.effective_user:
return
await query.answer()
parts = (query.data or "").split(":")
if len(parts) != 3:
return
_, code, price_str = parts
plan_label = (
"YouTube Premium Individual (1 Month)"
if code == "1m"
else "YouTube Premium Individual (3 Months)"
)
store: OrderStore = context.bot_data["store"]
order = await store.create_order(
user_id=update.effective_user.id,
username=update.effective_user.username,
plan_name=plan_label,
price_bdt=int(price_str),
)
payment_number = os.getenv("PAYMENT_NUMBER", "01XXXXXXXXX")
await query.edit_message_text(
f"🧾 নতুন অর্ডার তৈরি হয়েছে\n"
f"অর্ডার আইডি: {order.order_id}\n"
f"প্ল্যান: {order.plan_name}\n"
f"পরিমাণ: ৳{order.price_bdt}\n\n"
f"পেমেন্ট নম্বর: {payment_number}\n"
f"পেমেন্ট শেষে 'পেমেন্ট সম্পন্ন করেছি' বাটনে চাপ দিন।",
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
await query.edit_message_text("অর্ডার খুঁজে পাওয়া যায়নি।")
return ConversationHandler.END
context.user_data["pending_order_id"] = order_id
await store.update_status(order_id, OrderStatus.AWAITING_CREDENTIALS)
await query.edit_message_text(
f"🔐 অর্ডার {order_id}-এর জন্য আপনার Gmail এবং Password দিন।\n"
f"ফরম্যাট: example@gmail.com:your_password",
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
pass
if not order_id:
await update.message.reply_text("সক্রিয় অর্ডার নেই। /start লিখুন।", parse_mode="Markdown")
return ConversationHandler.END
parsed = parse_credentials(raw_text)
if not parsed:
await update.message.reply_text(
"⚠️ ফরম্যাট সঠিক নয়। email@gmail.com:password ফরম্যাটে দিন।"
)
return WAITING_CREDENTIALS
email, password = parsed
order = await store.get_order(order_id)
if not order:
await update.message.reply_text("অর্ডার রেকর্ড পাওয়া যায়নি।")
return ConversationHandler.END
order.customer_email = email
await store.update_status(order_id, OrderStatus.QUEUED)
await queue.put(
{
"order_id": otext: ContextTypes.DEFAULT_TYPE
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
