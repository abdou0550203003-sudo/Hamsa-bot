import asyncio
import os
import logging
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import CommandStart
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, LabeledPrice, PreCheckoutQuery
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from pytonpay import PyTonPay, Currency
from pytonpay.contrib.aiogram import PyTonPayMiddleware, send_invoice_message
import sqlite3

# --- الإعدادات الأساسية ---
BOT_TOKEN = os.getenv("BOT_TOKEN")
MERCHANT_WALLET = os.getenv("MERCHANT_WALLET") # عنوان محفظة TON الخاصة بك
TONPAY_SECRET = os.getenv("TONPAY_SECRET", "my_super_secret_key") # مفتاح أمان عشوائي
WEBHOOK_URL = os.getenv("WEBHOOK_URL") # رابط Render الخاص بك، مثال: https://mybot.onrender.com

logging.basicConfig(level=logging.INFO)

# --- تهيئة قاعدة البيانات ---
conn = sqlite3.connect("whispers.db")
cursor = conn.cursor()
cursor.execute("""CREATE TABLE IF NOT EXISTS whispers 
                  (id TEXT PRIMARY KEY, text TEXT, target_id INTEGER, is_paid INTEGER DEFAULT 0)""")
cursor.execute("""CREATE TABLE IF NOT EXISTS user_payments 
                  (user_id INTEGER, whisper_id TEXT, PRIMARY KEY (user_id, whisper_id))""")
conn.commit()

# --- تهيئة البوت و pytonpay ---
bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher()
router = Router()
dp.include_router(router)

# تهيئة pytonpay لربط محفظة TON
pay_client = PyTonPay(
    merchant_wallet=MERCHANT_WALLET,
    secret_key=TONPAY_SECRET,
    testnet=False, # اجعلها True للتجربة
)
dp.message.middleware(PyTonPayMiddleware(pay_client))
dp.callback_query.middleware(PyTonPayMiddleware(pay_client))

# --- أوامر البوت ---
@router.message(CommandStart())
async def start_cmd(message: Message):
    await message.answer("مرحباً! أرسل الهمسة بالصيغة التالية:\n`نص الهمسة @username`", parse_mode="Markdown")

# --- إنشاء همسة (يتم استدعاؤها عند كتابة نص يحتوي على @) ---
@router.message(F.text.regexp(r".+@\w+"))
async def create_whisper(message: Message):
    try:
        text, target = message.text.rsplit(" ", 1)
    except ValueError:
        return
    
    import uuid
    whisper_id = str(uuid.uuid4())[:8]
    
    cursor.execute("INSERT INTO whispers (id, text, target_id) VALUES (?, ?, ?)", 
                   (whisper_id, text, target))
    conn.commit()
    
    buttons = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🤫 فتح الهمسة", callback_data=f"open_{whisper_id}")]
    ])
    
    await message.reply(f"🔒 **همسة سرية لـ {target}**\n\nانقر على الزر أدناه لقراءتها.", reply_markup=buttons)

# --- معالجة ضغطات الأزرار (فتح / دفع) ---
@router.callback_query(F.data.startswith("open_"))
async def open_whisper(callback: CallbackQuery):
    whisper_id = callback.data.split("_")[1]
    user_id = callback.from_user.id
    
    cursor.execute("SELECT text, target_id, is_paid FROM whispers WHERE id=?", (whisper_id,))
    row = cursor.fetchone()
    if not row:
        return await callback.answer("الهمسة غير موجودة!", show_alert=True)
    
    whisper_text, target_id, is_paid = row
    
    # المستلم الأصلي يفتحها مجاناً
    if str(user_id) == str(target_id):
        return await callback.answer(f"🔓 الهمسة: {whisper_text}", show_alert=True)
    
    # التحقق مما إذا كان المستخدم قد دفع مسبقاً
    cursor.execute("SELECT 1 FROM user_payments WHERE user_id=? AND whisper_id=?", (user_id, whisper_id))
    if cursor.fetchone():
        return await callback.answer(f"🔓 الهمسة: {whisper_text}", show_alert=True)
    
    # إرسال فاتورة دفع بنجمة واحدة (XTR)
    prices = [LabeledPrice(label="فتح الهمسة ⭐", amount=1)]
    await bot.send_invoice(
        chat_id=user_id,
        title="فتح همسة سرية",
        description="🔓 ادفع نجمة واحدة لفتح هذه الهمسة",
        payload=f"whisper_{whisper_id}",
        provider_token="", # اتركه فارغاً للنجوم
        currency="XTR", # عملة النجوم
        prices=prices,
    )
    await callback.answer()

# --- تأكيد الدفع (Pre-checkout) ---
@router.pre_checkout_query()
async def pre_checkout(query: PreCheckoutQuery):
    await query.answer(ok=True)

# --- نجاح الدفع ---
@router.message(F.successful_payment)
async def successful_payment(message: Message):
    payload = message.successful_payment.invoice_payload
    whisper_id = payload.split("_")[1]
    user_id = message.from_user.id
    
    cursor.execute("UPDATE whispers SET is_paid=1 WHERE id=?", (whisper_id,))
    cursor.execute("INSERT OR IGNORE INTO user_payments (user_id, whisper_id) VALUES (?, ?)", (user_id, whisper_id))
    conn.commit()
    
    cursor.execute("SELECT text FROM whispers WHERE id=?", (whisper_id,))
    text = cursor.fetchone()[0]
    
    await message.answer(f"⭐ تم الدفع بنجاح!\n\n🔓 الهمسة: {text}")

# --- تشغيل البوت باستخدام Webhook (لـ Render) ---
async def main():
    await bot.set_webhook(WEBHOOK_URL)
    from aiohttp import web
    
    async def handle(request):
        data = await request.json()
        await dp.feed_raw_update(bot, data)
        return web.Response(text="OK")
    
    app = web.Application()
    app.router.add_post("/webhook", handle)
    
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", int(os.getenv("PORT", 8080)))
    await site.start()
    print("Bot is running via Webhook...")
    await asyncio.Event().wait()

if __name__ == "__main__":
    asyncio.run(main())
