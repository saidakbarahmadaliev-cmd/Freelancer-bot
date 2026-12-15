"""
Umumiy bo'lim: /start, kanaldagi deep-link orqali kirish, /cancel (bekor qilish)
va Platforma qoidalari va yordam oynasi.
"""

from typing import Any

from aiogram import Bot, F
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from config.settings import CHANNEL_LINK
from database.connection import get_int_setting
from database.queries import ensure_user
from handlers.client import send_order_card
from handlers.routers import menu_router
from keyboards.buttons import (
    BTN_CANCEL,
    BTN_FREELANCER,
    BTN_NEW_ORDER,
    BTN_RULES,
    main_menu_kb,
)
from utils.helpers import (
    check_blocked,
    esc,
    fmt_money,
    fmt_remaining,
    fmt_time,
    is_admin_user,
    is_user_frozen,
)


@menu_router.message(CommandStart(deep_link=True))
async def cmd_start_deeplink(message: Message, command: CommandObject, state: FSMContext, bot: Bot):
    """Kanaldagi 'Buyurtmani olish' tugmasidan kelgan foydalanuvchini kutib oladi."""
    await state.clear()
    user = ensure_user(message.from_user)
    blocked_msg = check_blocked(user)
    if blocked_msg:
        await message.answer(blocked_msg)
        return

    args = (command.args or "").strip()
    if args.startswith("order_") and args[6:].isdigit():
        order_id = int(args[6:])
        await message.answer("📋 Buyurtma tafsilotlari yuklanmoqda...", reply_markup=main_menu_kb(user))
        await send_order_card(bot, message.chat.id, user, order_id)
        return

    await send_welcome(message, user)


@menu_router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    """Oddiy /start buyrug'i uchun xush kelibsiz xabari."""
    await state.clear()
    user = ensure_user(message.from_user)
    blocked_msg = check_blocked(user)
    if blocked_msg:
        await message.answer(blocked_msg)
        return
    await send_welcome(message, user)


async def send_welcome(message: Message, user: Any):
    """Asosiy tanishtiruv oynasi."""
    role_badge = "👑 Admin" if is_admin_user(user) else ("👨‍💻 Freelancer" if user["is_freelancer"] else "👤 Mijoz")
    freeze_note = ""
    if is_user_frozen(user):
        freeze_note = (
            f"\n\n❄️ <b>Diqqat:</b> Hisobingiz past baho sababli "
            f"<b>{fmt_time(user['frozen_until'])}</b> gacha muzlatilgan "
            f"(qoldi: {fmt_remaining(user['frozen_until'])})."
        )

    text = (
        f"Assalomu alaykum, <b>{esc(user['full_name'])}</b>! 👋\n"
        f"<b>Freelancer Xizmati</b> rasmiy botiga xush kelibsiz.\n\n"
        f"🪪 Holatingiz: <b>{role_badge}</b>\n"
        f"💰 Elektron balansingiz: <b>{fmt_money(user['balance'])}</b>\n"
        f"📢 Buyurtmalar kanali: {CHANNEL_LINK}"
        f"{freeze_note}\n\n"
        f"🔹 <b>Mijoz bo'lsangiz:</b> Elektron hamyonni to'ldiring va «{BTN_NEW_ORDER}» tugmasi orqali buyurtma qoldiring.\n"
        f"🔹 <b>Freelancer bo'lsangiz:</b> «{BTN_FREELANCER}» orqali ro'yxatdan o'ting va kanaldagi buyurtmalarni olib ishlang!"
    )
    await message.answer(text, reply_markup=main_menu_kb(user), disable_web_page_preview=True)


@menu_router.message(Command("cancel"))
@menu_router.message(F.text == BTN_CANCEL)
async def cmd_cancel(message: Message, state: FSMContext):
    """Har qanday davom etayotgan kiritish jarayonini bekor qiladi."""
    await state.clear()
    user = ensure_user(message.from_user)
    await message.answer("❌ Amal bekor qilindi. Asosiy menyudasiz.", reply_markup=main_menu_kb(user))


@menu_router.message(F.text == BTN_RULES)
async def show_rules_and_help(message: Message, state: FSMContext):
    """Platforma qoidalari, to'lov tizimi va jazo tartibini tushuntiradi."""
    await state.clear()
    user = ensure_user(message.from_user)
    comm = get_int_setting("commission_percent")
    freeze_days = get_int_setting("freeze_days")
    low_max = get_int_setting("low_rating_max")

    text = (
        "📖 <b>PLATFORMA QOIDALARI VA ISHLASH TARTIBI</b>\n\n"
        "1️⃣ <b>Elektron pul tizimi:</b>\n"
        "• Mijoz avval «💰 Elektron hamyon» bo'limida ko'rsatilgan karta raqamiga pul o'tkazib chek yuboradi.\n"
        "• Admin tekshirib tasdiqlagach, mijozning elektron balansi to'ldiriladi.\n"
        "• Barcha hisob-kitoblar bot ichida xavfsiz elektron pul orqali amalga oshiriladi.\n\n"
        "2️⃣ <b>Buyurtma berish va olish:</b>\n"
        f"• Mijoz balansida pul bo'lmasa ham buyurtma e'lonini {CHANNEL_LINK} kanaliga joylay oladi!\n"
        "• Agar mijoz balansida pul yetarli bo'lsa, summa darhol escrow'da band qilinadi; aks holda mijoz ishni qabul qilishdan oldin hamyonini to'ldiradi.\n"
        "• Kanaldan birinchi bo'lib buyurtmani olgan freelancer darhol ishni boshlaydi.\n\n"
        "3️⃣ <b>Muloqot, ishni topshirish va Freelancer Darajalari:</b>\n"
        "• Mijoz va freelancer shaxsiy kontakt almashmasdan, <b>faqat bot orqali</b> yozishadi.\n"
        f"• Freelancer tayyor ishni botga yuklaydi. Mijoz «✅ Qabul qilish» tugmasini bosgach, pul ({comm}% xizmat komissiyasi ayrilgan holda) freelancerning yechib olinadigan hisobiga tushadi.\n"
        "• 🏅 <b>Ishonchlilik darajasi:</b> Sifatli topshirilgan har bir ish uchun freelancerga ishonchlilik ballari qo'shilib, darajasi oshib boradi:\n"
        "  🌱 1-daraja: Boshlang'ich (0+ ball)\n"
        "  🥉 2-daraja: Tajribali (30+ ball)\n"
        "  🥈 3-daraja: Ishonchli Usta ✅ (80+ ball)\n"
        "  🥇 4-daraja: Ekspert 🛡 (180+ ball)\n"
        "  💎 5-daraja: Elita / Pro 👑 (350+ ball)\n\n"
        "4️⃣ <b>Jazo va qonunlar (MUHIM!):</b>\n"
        f"• Agar freelancerning ishi mijozga yoqmasa va mijoz <b>juda past baho (1⭐ yoki {low_max}⭐)</b> qo'ysa:\n"
        f"  — Freelancerning hisobi avtomatik <b>{freeze_days} kunga muzlatiladi</b>.\n"
        f"  — Muzlatilgan {freeze_days} kun davomida freelancer yangi buyurtma ololmaydi va hisobidan pul yecha olmaydi.\n"
        "  — Mijozga pullar qaytarilmaydi (pul freelancer hisobida 3 kun muzlab turadi).\n\n"
        "👨‍💼 <b>Bosh admin:</b> @tradecoder_997"
    )
    await message.answer(text, reply_markup=main_menu_kb(user), disable_web_page_preview=True)
