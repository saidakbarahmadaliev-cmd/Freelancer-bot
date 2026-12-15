"""
Muloqot bo'limi: Mijoz va Freelancer o'rtasida faqat bot orqali (anonim tarzda)
matn, rasm va fayllar almashish.
"""

from aiogram import Bot, F
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from config.settings import log
from database.connection import db_exec, db_one
from database.queries import ensure_user, user_by_id
from handlers.routers import router
from keyboards.buttons import ALL_MENU_BUTTONS, cancel_kb, ikb, main_menu_kb
from states.fsm_states import ChatRelayState
from utils.helpers import esc, now_ts


@router.callback_query(F.data.startswith("chat:write:"))
async def cb_start_order_chat(call: CallbackQuery, state: FSMContext):
    """Mijoz va freelancer faqat bot orqali yozishishi uchun xabar kiritish rejimini yoqadi."""
    order_id = int(call.data.split(":")[2])
    user = ensure_user(call.from_user)
    order = db_one("SELECT * FROM orders WHERE id=?", (order_id,))

    if not order or order["status"] not in ("in_progress", "delivered"):
        await call.answer("Faqat bajarilayotgan buyurtmalar bo'yicha yozishish mumkin!", show_alert=True)
        return
    if user["id"] not in (order["client_id"], order["freelancer_id"]):
        await call.answer("Ruxsat yo'q!", show_alert=True)
        return

    target_label = "Freelancerga" if user["id"] == order["client_id"] else "Mijozga"
    await call.answer()
    await state.set_state(ChatRelayState.message)
    await state.update_data(order_id=order_id)
    await call.message.answer(
        f"💬 <b>Buyurtma #{order_id} bo'yicha {target_label} xabar yuborish:</b>\n\n"
        f"Matn, rasm yoki fayl yuboring (shaxsiy profilingiz sir saqlanadi):",
        reply_markup=cancel_kb(),
    )


@router.message(ChatRelayState.message)
async def relay_order_message(message: Message, state: FSMContext, bot: Bot):
    """Mijozdan freelancerga yoki freelancerdan mijozga xabarni bot orqali anonim yetkazadi."""
    if message.text in ALL_MENU_BUTTONS:
        await state.clear()
        return

    data = await state.get_data()
    order_id = data["order_id"]
    user = ensure_user(message.from_user)
    order = db_one("SELECT * FROM orders WHERE id=?", (order_id,))
    await state.clear()

    if not order or order["status"] not in ("in_progress", "delivered"):
        await message.answer("⚠️ Bu buyurtma bo'yicha muloqot yakunlangan.", reply_markup=main_menu_kb(user))
        return

    if user["id"] == order["client_id"]:
        sender_role = "client"
        sender_title = "👤 Mijozdan"
        receiver = user_by_id(order["freelancer_id"])
    elif user["id"] == order["freelancer_id"]:
        sender_role = "freelancer"
        sender_title = "👨‍💻 Freelancerdan"
        receiver = user_by_id(order["client_id"])
    else:
        await message.answer("⚠️ Ruxsat yo'q.", reply_markup=main_menu_kb(user))
        return

    if not receiver:
        await message.answer("⚠️ Qabul qiluvchi topilmadi.", reply_markup=main_menu_kb(user))
        return

    try:
        await bot.send_message(
            receiver["tg_id"],
            f"💬 <b>Buyurtma #{order_id} ({esc(order['title'])}) — {sender_title} yangi xabar:</b>",
        )
        await message.copy_to(
            receiver["tg_id"],
            reply_markup=ikb([("↩️ Javob yozish", f"chat:write:{order_id}")]),
        )
        db_exec(
            "INSERT INTO order_messages (order_id, sender_id, sender_role, chat_id, message_id, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (order_id, user["id"], sender_role, message.chat.id, message.message_id, now_ts()),
        )
        await message.answer("✅ Xabaringiz yetkazildi!", reply_markup=main_menu_kb(user))
    except Exception as e:
        log.warning("Anonim chat xabari bormadi: %s", e)
        await message.answer("⚠️ Xabarni yetkazib bo'lmadi.", reply_markup=main_menu_kb(user))
