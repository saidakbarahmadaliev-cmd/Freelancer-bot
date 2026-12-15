"""
Botdagi barcha tugmalar matni, Reply va Inline klaviaturalar.
"""

from typing import Any

from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

from database.connection import db_one
from utils.helpers import is_admin_user, now_ts

BTN_NEW_ORDER = "📝 Buyurtma berish"
BTN_MY_ORDERS = "📦 Buyurtmalarim"
BTN_WALLET = "💰 Elektron hamyon"
BTN_FREELANCER = "👨‍💻 Freelancer bo'limi"
BTN_RULES = "ℹ️ Qoidalar va Yordam"
BTN_ADMIN_PANEL = "🔐 Admin panel"
BTN_CANCEL = "❌ Bekor qilish"

ALL_MENU_BUTTONS = {
    BTN_NEW_ORDER,
    BTN_MY_ORDERS,
    BTN_WALLET,
    BTN_FREELANCER,
    BTN_RULES,
    BTN_ADMIN_PANEL,
}

ORDER_STATUS_TEXT = {
    "open": "🟢 Kanalda ochiq (freelancer kutilmoqda)",
    "in_progress": "🛠 Freelancer ishlamoqda",
    "delivered": "📤 Ish topshirildi (mijoz tekshirmoqda)",
    "completed": "✅ Yakunlangan",
    "cancelled": "❌ Bekor qilingan",
}


def main_menu_kb(user: Any) -> ReplyKeyboardMarkup:
    """Foydalanuvchi roliga mos asosiy menyu tugmalarini qaytaradi."""
    rows = [
        [KeyboardButton(text=BTN_NEW_ORDER), KeyboardButton(text=BTN_MY_ORDERS)],
        [KeyboardButton(text=BTN_WALLET), KeyboardButton(text=BTN_FREELANCER)],
        [KeyboardButton(text=BTN_RULES)],
    ]
    if is_admin_user(user):
        rows.append([KeyboardButton(text=BTN_ADMIN_PANEL)])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def cancel_kb() -> ReplyKeyboardMarkup:
    """Jarayonni bekor qilish klaviaturasi."""
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=BTN_CANCEL)]],
        resize_keyboard=True,
    )


def deadline_kb() -> ReplyKeyboardMarkup:
    """Muddatni tez tanlash yoki qo'lda yozish uchun qulay klaviatura."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="1 kun"), KeyboardButton(text="3 kun"), KeyboardButton(text="5 kun")],
            [KeyboardButton(text="1 hafta"), KeyboardButton(text=BTN_CANCEL)],
        ],
        resize_keyboard=True,
    )


def ikb(*rows: list[tuple[str, str]]) -> InlineKeyboardMarkup:
    """Inline klaviatura yasash uchun qulay yordamchi funksiya."""
    inline_rows = []
    for row in rows:
        btns = []
        for text, data in row:
            if data.startswith("http://") or data.startswith("https://"):
                btns.append(InlineKeyboardButton(text=text, url=data))
            else:
                btns.append(InlineKeyboardButton(text=text, callback_data=data))
        inline_rows.append(btns)
    return InlineKeyboardMarkup(inline_keyboard=inline_rows)


def order_confirm_kb() -> InlineKeyboardMarkup:
    """Buyurtmani tasdiqlash va e'lon qilish inline tugmalari."""
    return ikb([
        ("✅ Tasdiqlash va Kanalga chiqarish", "client:pub_ok"),
        ("❌ Bekor qilish", "client:pub_no"),
    ])


def rating_keyboard(order_id: int) -> InlineKeyboardMarkup:
    """1 dan 5 yulduzgacha baholash tugmalari (1 va 2 yulduz — jazo beradi)."""
    return ikb(
        [("⭐ 1 (Jazo)", f"rate:{order_id}:1"), ("⭐⭐ 2 (Jazo)", f"rate:{order_id}:2")],
        [("⭐⭐⭐ 3", f"rate:{order_id}:3"), ("⭐⭐⭐⭐ 4", f"rate:{order_id}:4"), ("⭐⭐⭐⭐⭐ 5", f"rate:{order_id}:5")],
    )


def admin_panel_kb() -> InlineKeyboardMarkup:
    """Admin panelning barcha boshqaruv bo'limlari tugmalari."""
    pending_topups = db_one("SELECT COUNT(*) AS c FROM topups WHERE status='pending'")["c"]
    pending_wds = db_one("SELECT COUNT(*) AS c FROM withdrawals WHERE status='pending'")["c"]
    active_orders = db_one("SELECT COUNT(*) AS c FROM orders WHERE status IN ('open','in_progress','delivered')")["c"]
    frozen_users = db_one("SELECT COUNT(*) AS c FROM users WHERE frozen_until > ?", (now_ts(),))["c"]

    return ikb(
        [("📊 To'liq statistika", "adm:stats")],
        [
            (f"📥 To'ldirishlar ({pending_topups})", "adm:topups_list"),
            (f"📤 Yechishlar ({pending_wds})", "adm:wds_list"),
        ],
        [
            ("💳 Foydalanuvchi va Balans", "adm:user_search"),
            (f"❄️ Muzlatilganlar ({frozen_users})", "adm:frozen_list"),
        ],
        [
            (f"📦 Buyurtmalar ({active_orders} faol)", "adm:orders_list"),
            ("⚙️ Tizim sozlamalari", "adm:settings"),
        ],
        [
            ("👑 Adminlar boshqaruvi", "adm:admins"),
            ("📢 Kanalni tekshirish", "adm:check_channel"),
        ],
        [("📨 Barchaga e'lon yuborish", "adm:broadcast")],
    )
