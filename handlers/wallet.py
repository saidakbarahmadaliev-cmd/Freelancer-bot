"""
Elektron hamyon bo'limi: balansni ko'rish, chek orqali balansni to'ldirish,
plastik kartaga pul yechib olish va operatsiyalar tarixi.
"""

from typing import Any

from aiogram import Bot, F
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from config.settings import log
from database.connection import db_all, db_insert_id, db_one, get_int_setting, get_setting
from database.queries import create_withdraw_request, ensure_user
from handlers.routers import menu_router, router
from keyboards.buttons import (
    ALL_MENU_BUTTONS,
    BTN_WALLET,
    cancel_kb,
    ikb,
    main_menu_kb,
)
from states.fsm_states import TopUpState, WithdrawState
from utils.helpers import (
    calc_commission,
    check_blocked,
    esc,
    fmt_money,
    fmt_remaining,
    fmt_time,
    is_user_frozen,
    notify_all_admins,
    now_ts,
    parse_amount,
)


@menu_router.message(F.text == BTN_WALLET)
async def wallet_menu(message: Message, state: FSMContext):
    """Foydalanuvchining elektron hamyoni, band summalar va amallar menyusi."""
    await state.clear()
    user = ensure_user(message.from_user)
    blocked_msg = check_blocked(user)
    if blocked_msg:
        await message.answer(blocked_msg)
        return
    await send_wallet_overview(message, user)


async def send_wallet_overview(target_msg: Message, user: Any):
    """Hamyon haqida batafsil ma'lumot chiqaradi."""
    client_escrow = db_one(
        "SELECT COALESCE(SUM(price), 0) AS s FROM orders "
        "WHERE client_id=? AND escrow_paid=1 AND status IN ('open', 'in_progress', 'delivered')",
        (user["id"],),
    )["s"]
    client_unpaid = db_one(
        "SELECT COALESCE(SUM(price), 0) AS s FROM orders "
        "WHERE client_id=? AND escrow_paid=0 AND status IN ('open', 'in_progress', 'delivered')",
        (user["id"],),
    )["s"]

    fl_orders = db_all(
        "SELECT price FROM orders WHERE freelancer_id=? AND status IN ('in_progress', 'delivered')",
        (user["id"],),
    )
    fl_pending = sum(calc_commission(r["price"])[1] for r in fl_orders)

    wd_pending = db_one(
        "SELECT COALESCE(SUM(amount), 0) AS s FROM withdrawals WHERE user_id=? AND status='pending'",
        (user["id"],),
    )["s"]

    lines = [
        "💰 <b>ELEKTRON HAMYON</b>\n",
        f"💳 Mavjud elektron balans: <b>{fmt_money(user['balance'])}</b>",
    ]
    if client_escrow > 0:
        lines.append(f"🔒 Buyurtmalaringizda band (escrow): <b>{fmt_money(client_escrow)}</b>")
    if client_unpaid > 0:
        lines.append(f"⏳ Hali to'lanmagan faol buyurtmalaringiz: <b>{fmt_money(client_unpaid)}</b>")
    if user["is_freelancer"]:
        lines.append(f"⏳ Bajarilayotgan ishlardan kutilmoqda: <b>{fmt_money(fl_pending)}</b>")
    if wd_pending > 0:
        lines.append(f"📤 Yechish jarayonida (admin tasdig'ida): <b>{fmt_money(wd_pending)}</b>")

    if is_user_frozen(user):
        lines.append(
            f"\n❄️ <b>HISOBINGIZ MUZLATILGAN!</b>\n"
            f"Muddat: <b>{fmt_time(user['frozen_until'])}</b> gacha ({fmt_remaining(user['frozen_until'])} qoldi).\n"
            f"Shu vaqtgacha pul yechib olish va yangi buyurtma olish cheklangan."
        )

    kb = ikb(
        [("➕ Balansni to'ldirish", "wal:topup"), ("📤 Pul yechish", "wal:withdraw")],
        [("📜 Operatsiyalar tarixi", "wal:history")],
    )
    await target_msg.answer("\n".join(lines), reply_markup=kb)


@router.callback_query(F.data == "wal:history")
async def cb_wallet_history(call: CallbackQuery):
    """Foydalanuvchining so'nggi 15 ta elektron pul harakatlarini ko'rsatadi."""
    user = ensure_user(call.from_user)
    rows = db_all(
        "SELECT * FROM transactions WHERE user_id=? ORDER BY id DESC LIMIT 15",
        (user["id"],),
    )
    await call.answer()
    if not rows:
        await call.message.answer("📜 Hozircha elektron pul harakatlari mavjud emas.")
        return

    tx_labels = {
        "topup": "➕ Hisob to'ldirildi",
        "escrow_hold": "🔒 Buyurtma uchun band qilindi",
        "order_payout": "💰 Ish uchun to'lov tushdi",
        "escrow_refund": "↩️ Bekor qilingan buyurtma puli qaytdi",
        "withdraw_hold": "📤 Kartaga yechish so'rovi",
        "withdraw_refund": "↩️ Rad etilgan yechish puli qaytdi",
        "admin_add": "🏦 Admin tomonidan qo'shildi",
        "admin_sub": "🏦 Admin tomonidan ayrildi",
    }
    lines = ["📜 <b>So'nggi pul operatsiyalari:</b>\n"]
    for r in rows:
        sign = "+" if r["amount"] > 0 else ""
        label = tx_labels.get(r["tx_type"], r["tx_type"])
        ord_part = f" [#{r['order_id']}]" if r["order_id"] else ""
        lines.append(f"• <b>{sign}{fmt_money(r['amount'])}</b> — {label}{ord_part} <i>({fmt_time(r['created_at'])})</i>")
    await call.message.answer("\n".join(lines))


# --- Elektron balansni to'ldirish (Mijoz karta raqamga o'tkazadi -> Admin tasdiqlaydi) ---

@router.callback_query(F.data == "wal:topup")
async def cb_topup_start(call: CallbackQuery, state: FSMContext):
    """Balansni to'ldirishni boshlash."""
    user = ensure_user(call.from_user)
    if check_blocked(user):
        await call.answer("Hisobingiz bloklangan!", show_alert=True)
        return
    await call.answer()
    min_topup = get_int_setting("min_topup")
    await state.set_state(TopUpState.amount)
    await call.message.answer(
        f"➕ <b>Elektron balansni to'ldirish</b>\n\n"
        f"Qancha miqdorda to'ldirmoqchisiz?\n"
        f"Summani so'mda yozing (minimal: <b>{fmt_money(min_topup)}</b>):",
        reply_markup=cancel_kb(),
    )


@router.message(TopUpState.amount, F.text)
async def topup_enter_amount(message: Message, state: FSMContext):
    """Mijoz kiritgan to'ldirish summasini qabul qilish va karta raqamni ko'rsatish."""
    if message.text in ALL_MENU_BUTTONS:
        await state.clear()
        return
    min_topup = get_int_setting("min_topup")
    amount = parse_amount(message.text)
    if amount is None or amount < min_topup:
        await message.answer(f"⚠️ Iltimos, kamida <b>{fmt_money(min_topup)}</b> miqdorida to'g'ri son kiriting:")
        return

    card_number = get_setting("card_number")
    card_owner = get_setting("card_owner")
    await state.update_data(amount=amount)
    await state.set_state(TopUpState.receipt)

    await message.answer(
        f"💳 <b>To'lov ma'lumotlari:</b>\n\n"
        f"Quyidagi karta raqamiga aynan <b>{fmt_money(amount)}</b> o'tkazing:\n\n"
        f"🔢 Karta: <code>{esc(card_number)}</code>\n"
        f"👤 Karta egasi: <b>{esc(card_owner)}</b>\n\n"
        f"📸 To'lovni amalga oshirgach, <b>to'lov chekining skrinshotini (rasm yoki fayl)</b> shu yerga yuboring.\n"
        f"Admin (@tradecoder_997) tekshirib elektron balansingizni yangilaydi.",
        reply_markup=cancel_kb(),
    )


@router.message(TopUpState.receipt, F.photo | F.document)
async def topup_receive_receipt(message: Message, state: FSMContext, bot: Bot):
    """To'lov chekini qabul qilib adminga yuboradi."""
    data = await state.get_data()
    user = ensure_user(message.from_user)
    amount = data["amount"]

    if message.photo:
        file_id = message.photo[-1].file_id
        rtype = "photo"
    else:
        file_id = message.document.file_id
        rtype = "document"

    topup_id = db_insert_id(
        "INSERT INTO topups (user_id, amount, receipt_file_id, receipt_type, status, created_at) "
        "VALUES (?, ?, ?, ?, 'pending', ?)",
        (user["id"], amount, file_id, rtype, now_ts()),
        commit=True,
    )
    await state.clear()

    await message.answer(
        f"✅ <b>To'lov cheki qabul qilindi! (So'rov #{topup_id})</b>\n\n"
        f"Summa: <b>{fmt_money(amount)}</b>\n"
        f"Admin to'lovni tekshirib tasdiqlashi bilan elektron balansingizga pul tushadi va sizga xabar keladi.",
        reply_markup=main_menu_kb(user),
    )

    caption = (
        f"📥 <b>YANGI BALANS TO'LDIRISH SO'ROVI #{topup_id}</b>\n\n"
        f"👤 Foydalanuvchi: <b>{esc(user['full_name'])}</b> "
        f"({('@' + esc(user['username'])) if user['username'] else 'username yoq'})\n"
        f"🆔 Telegram ID: <code>{user['tg_id']}</code>\n"
        f"💵 Summa: <b>{fmt_money(amount)}</b>\n"
        f"🕒 Vaqt: {fmt_time(now_ts())}\n\n"
        f"Kartangizga pul tushganini tekshirib tasdiqlang:"
    )
    markup = ikb([
        ("✅ Tasdiqlash", f"adm:topup:ok:{topup_id}"),
        ("❌ Rad etish", f"adm:topup:no:{topup_id}"),
    ])
    admins = db_all("SELECT tg_id FROM users WHERE is_admin=1")
    for adm in admins:
        try:
            if rtype == "photo":
                await bot.send_photo(adm["tg_id"], file_id, caption=caption, reply_markup=markup)
            else:
                await bot.send_document(adm["tg_id"], file_id, caption=caption, reply_markup=markup)
        except Exception as e:
            log.warning("Adminga chek yuborilmadi (%s): %s", adm["tg_id"], e)


@router.message(TopUpState.receipt)
async def topup_wrong_receipt(message: Message):
    """Chek o'rniga oddiy matn yuborilsa ogohlantirish."""
    await message.answer(
        "⚠️ Iltimos, to'lov chekining <b>rasmini (skrinshot)</b> yoki faylini yuboring (bekor qilish uchun: ❌ Bekor qilish)."
    )


# --- Elektron balansdan pul yechib olish (Freelancer / Mijoz) ---

@router.callback_query(F.data == "wal:withdraw")
async def cb_withdraw_start(call: CallbackQuery, state: FSMContext):
    """Pul yechishni boshlash (muzlatilgan hisoblarga ruxsat berilmaydi!)."""
    user = ensure_user(call.from_user)
    if check_blocked(user):
        await call.answer("Hisobingiz bloklangan!", show_alert=True)
        return

    if is_user_frozen(user):
        await call.answer(
            f"❄️ Hisobingiz muzlatilgan! Qolgan vaqt: {fmt_remaining(user['frozen_until'])}",
            show_alert=True,
        )
        await call.message.answer(
            f"❄️ <b>Pul yechish vaqtincha cheklangan!</b>\n\n"
            f"Mijoz tomonidan qo'yilgan past baho sababli hisobingiz "
            f"<b>{fmt_time(user['frozen_until'])}</b> gacha muzlatilgan.\n"
            f"⏳ Qolgan muddat: <b>{fmt_remaining(user['frozen_until'])}</b>."
        )
        return

    min_wd = get_int_setting("min_withdraw")
    if user["balance"] < min_wd:
        await call.answer("Balans yetarli emas", show_alert=True)
        await call.message.answer(
            f"⚠️ Pul yechish uchun minimal summa: <b>{fmt_money(min_wd)}</b>.\n"
            f"Sizning hozirgi balansingiz: <b>{fmt_money(user['balance'])}</b>."
        )
        return

    await call.answer()
    await state.set_state(WithdrawState.amount)
    await call.message.answer(
        f"📤 <b>Elektron hamyondan pul yechish</b>\n\n"
        f"Mavjud balans: <b>{fmt_money(user['balance'])}</b>\n"
        f"Minimal yechish summasi: <b>{fmt_money(min_wd)}</b>\n\n"
        f"Qancha yechib olmoqchisiz? Summani yozing:",
        reply_markup=cancel_kb(),
    )


@router.message(WithdrawState.amount, F.text)
async def withdraw_enter_amount(message: Message, state: FSMContext):
    """Yechiladigan summani tekshirish."""
    user = ensure_user(message.from_user)
    if is_user_frozen(user):
        await state.clear()
        await message.answer(
            "❄️ Hisobingiz muzlatilganligi sababli pul yechib bo'lmaydi.",
            reply_markup=main_menu_kb(user),
        )
        return

    min_wd = get_int_setting("min_withdraw")
    amount = parse_amount(message.text)
    if amount is None or amount < min_wd or amount > user["balance"]:
        await message.answer(
            f"⚠️ Summa kamida <b>{fmt_money(min_wd)}</b> va ko'pi bilan balansingiz "
            f"(<b>{fmt_money(user['balance'])}</b>) miqdorida bo'lishi kerak:"
        )
        return

    await state.update_data(amount=amount)
    await state.set_state(WithdrawState.card_info)
    await message.answer(
        "💳 Pul o'tkazilishi kerak bo'lgan <b>plastik karta raqamingiz va karta egasining ism-familiyasini</b> yozing:\n"
        "<i>Masalan: 8600 1234 5678 9012 Aliyev Vali</i>",
        reply_markup=cancel_kb(),
    )


@router.message(WithdrawState.card_info, F.text)
async def withdraw_enter_card(message: Message, state: FSMContext, bot: Bot):
    """Karta ma'lumotlarini olib, pul yechish so'rovini adminga yuboradi."""
    user = ensure_user(message.from_user)
    if is_user_frozen(user):
        await state.clear()
        await message.answer("❄️ Hisobingiz muzlatilgan!", reply_markup=main_menu_kb(user))
        return

    card_info = message.text.strip()
    if len(card_info) < 12 or len(card_info) > 120:
        await message.answer("⚠️ Iltimos, to'liq karta raqami va ism-familiyani to'g'ri yozing:")
        return

    data = await state.get_data()
    amount = data["amount"]
    wd_id = await create_withdraw_request(user["id"], amount, card_info)
    await state.clear()

    if wd_id is None:
        await message.answer("⚠️ Balansingizda yetarli mablag' mavjud emas.", reply_markup=main_menu_kb(user))
        return

    await message.answer(
        f"✅ <b>Pul yechish so'rovi #{wd_id} yuborildi!</b>\n\n"
        f"💵 Summa: <b>{fmt_money(amount)}</b>\n"
        f"💳 Karta: <code>{esc(card_info)}</code>\n\n"
        f"Admin kartangizga o'tkazmani bajargach sizga xabar keladi.",
        reply_markup=main_menu_kb(user),
    )

    await notify_all_admins(
        bot,
        f"📤 <b>PUL YECHISH SO'ROVI #{wd_id}</b>\n\n"
        f"👤 Foydalanuvchi: <b>{esc(user['full_name'])}</b> "
        f"({('@' + esc(user['username'])) if user['username'] else 'username yoq'})\n"
        f"🆔 Telegram ID: <code>{user['tg_id']}</code>\n"
        f"💵 Summa: <b>{fmt_money(amount)}</b>\n"
        f"💳 Karta: <code>{esc(card_info)}</code>\n"
        f"🕒 Vaqt: {fmt_time(now_ts())}",
        reply_markup=ikb([
            ("✅ To'landi (Tasdiqlash)", f"adm:wd:paid:{wd_id}"),
            ("❌ Rad etish (Pul qaytadi)", f"adm:wd:no:{wd_id}"),
        ]),
    )
