"""
Mijoz bo'limi: yangi buyurtma yaratish (1/4..4/4 + tasdiqlash), vakansiyalar kanaliga e'lon chiqarish
va tahrirlash, mening buyurtmalarim ro'yxati hamda buyurtma kartasi ko'rinishi.
"""

import asyncio
from typing import Any

from aiogram import Bot, F
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from config.settings import CHANNEL_LINK, get_bot_username, log
from database.connection import db_all, db_exec, db_one, get_int_setting, get_setting
from database.queries import create_order_with_escrow, ensure_user, user_by_id
from handlers.routers import menu_router, router
from keyboards.buttons import (
    BTN_MY_ORDERS,
    BTN_NEW_ORDER,
    ORDER_STATUS_TEXT,
    cancel_kb,
    deadline_kb,
    ikb,
    main_menu_kb,
    order_confirm_kb,
)
from states.fsm_states import NewOrderState
from utils.helpers import (
    avg_rating_str,
    calc_commission,
    check_blocked,
    esc,
    fmt_money,
    fmt_time,
    format_level_badge,
    is_admin_user,
    is_user_frozen,
    notify_all_admins,
    parse_amount,
)


def safe_desc_html(text: str, max_chars: int = 2400) -> str:
    """Uzun tavsiflarni Telegram 4096 belgilik limitidan oshib ketmasligi uchun xavfsiz formatlaydi."""
    raw = str(text or "").strip()
    if len(raw) > max_chars:
        return esc(raw[:max_chars]) + "…"
    return esc(raw)


def format_channel_post(order: Any) -> str:
    """Kanalga chiqadigan buyurtma e'loni matnini shakllantiradi."""
    _, net = calc_commission(order["price"])
    status = order["status"]
    pay_badge = (
        "🛡 Kafolatlangan (Escrow band qilingan)"
        if order["escrow_paid"]
        else "⏳ Ish yakunida to'lanadi"
    )
    att_line = (
        "📎 <b>Biriktirma:</b> TZ fayl/rasm mavjud (bot ichida ko'ring)\n"
        if ("attachment_file_id" in order.keys() and order["attachment_file_id"])
        else ""
    )

    header = (
        f"🆕 <b>YANGI BUYURTMA #{order['id']}</b>"
        if status == "open"
        else f"🔒 <b>BUYURTMA #{order['id']} ({ORDER_STATUS_TEXT.get(status, status)})</b>"
    )
    text = (
        f"{header}\n\n"
        f"📌 <b>Buyurtma:</b> {esc(order['title'])}\n"
        f"📝 <b>Tavsif:</b>\n{safe_desc_html(order['description'])}\n\n"
        f"{att_line}"
        f"⏳ <b>Muddat:</b> {esc(order['deadline'])}\n"
        f"💵 <b>Buyurtma budjeti:</b> {fmt_money(order['price'])}\n"
        f"💰 <b>Freelancer oladigan sof to'lov:</b> <b>{fmt_money(net)}</b>\n"
        f"💳 <b>To'lov holati:</b> {pay_badge}\n"
    )
    if status == "open":
        text += "\n⚡️ <i>Birinchi bo'lib tugmani bosgan freelancer buyurtmani oladi va ishni boshlaydi!</i>"
    elif status == "cancelled":
        text += "\n❌ <i>Buyurtma bekor qilingan.</i>"
    else:
        text += "\n✅ <i>Buyurtma freelancer tomonidan olingan.</i>"
    return text


async def publish_order_to_channel(bot: Bot, order_id: int) -> tuple[bool, str]:
    """Buyurtmani kanalga joylaydi. (muvaffaqiyat, xatolik_matni) qaytaradi."""
    order = db_one("SELECT * FROM orders WHERE id=?", (order_id,))
    if not order:
        return False, "Buyurtma topilmadi"
    if order["channel_msg_id"]:
        return True, ""
    channel_id = (get_setting("channel_id") or "").strip()
    if not channel_id:
        return False, "Kanal sozlanmagan"
    bot_uname = get_bot_username()
    try:
        sent = await bot.send_message(
            chat_id=channel_id,
            text=format_channel_post(order),
            reply_markup=ikb([
                ("🚀 Buyurtmani olish", f"https://t.me/{bot_uname}?start=order_{order_id}")
            ]),
            disable_web_page_preview=True,
        )
        db_exec("UPDATE orders SET channel_msg_id=? WHERE id=?", (sent.message_id, order_id))
        return True, ""
    except Exception as e:
        log.error("Kanalga buyurtma yuborilmadi (#%s): %s", order_id, e)
        return False, str(e)


async def republish_pending_orders(bot: Bot) -> tuple[int, int, str]:
    """Kanalga chiqmay qolgan barcha ochiq buyurtmalarni qayta joylaydi. (chiqdi, xato, oxirgi_xato)."""
    rows = db_all("SELECT id FROM orders WHERE status='open' AND channel_msg_id IS NULL ORDER BY id")
    ok_cnt, fail_cnt, last_err = 0, 0, ""
    for r in rows:
        ok, err = await publish_order_to_channel(bot, r["id"])
        if ok:
            ok_cnt += 1
        else:
            fail_cnt += 1
            last_err = err
        await asyncio.sleep(0.5)
    return ok_cnt, fail_cnt, last_err


async def update_channel_post(bot: Bot, order_id: int) -> None:
    """Buyurtma olinganda yoki bekor bo'lganda kanaldagi e'lonni yangilab tugmani olib tashlaydi."""
    order = db_one("SELECT * FROM orders WHERE id=?", (order_id,))
    if not order or not order["channel_msg_id"]:
        return
    channel_id = get_setting("channel_id")
    if not channel_id:
        return
    bot_uname = get_bot_username()
    try:
        markup = None
        if order["status"] == "open":
            markup = ikb([("🚀 Buyurtmani olish", f"https://t.me/{bot_uname}?start=order_{order_id}")])
        await bot.edit_message_text(
            text=format_channel_post(order),
            chat_id=channel_id,
            message_id=order["channel_msg_id"],
            reply_markup=markup,
        )
    except Exception as e:
        log.warning("Kanaldagi post (#%s) yangilanmadi: %s", order_id, e)


@menu_router.message(F.text == BTN_NEW_ORDER)
async def client_new_order_start(message: Message, state: FSMContext):
    """Mijoz yangi buyurtma qoldirishni boshlaydi (balansda pul bo'lmasa ham ruxsat beriladi!)."""
    await state.clear()
    user = ensure_user(message.from_user)
    blocked_msg = check_blocked(user)
    if blocked_msg:
        await message.answer(blocked_msg)
        return

    await state.set_state(NewOrderState.title)
    await message.answer(
        "📝 <b>Yangi buyurtma yaratish (1/4)</b>\n\n"
        "Buyurtmaning <b>qisqa nomini (sarlavhasini)</b> yozing:\n"
        "<i>Masalan: Telegram bot tuzish, Logotip chizish, Maqola tarjima qilish</i>\n\n"
        f"💡 <i>Hozirgi elektron balansingiz: {fmt_money(user['balance'])} (balansda pul bo'lmasa ham e'lon joylashingiz mumkin).</i>",
        reply_markup=cancel_kb(),
    )


@router.message(NewOrderState.title)
async def client_order_title(message: Message, state: FSMContext):
    """Buyurtma nomini qabul qilish."""
    title = (message.text or message.caption or "").strip()
    if not title:
        await message.answer("⚠️ Iltimos, buyurtmaning qisqa nomini (sarlavhasini) matn ko'rinishida yozing:")
        return
    if len(title) < 2 or len(title) > 150:
        await message.answer("⚠️ Sarlavha 2 tadan 150 tagacha belgidan iborat bo'lishi kerak:")
        return

    await state.update_data(title=title, attachment_file_id="", attachment_type="")
    await state.set_state(NewOrderState.description)
    await message.answer(
        "📝 <b>Yangi buyurtma yaratish (2/4)</b>\n\n"
        "Buyurtma bo'yicha <b>loyiha tavsifini (texnik topshiriqni)</b> yozing:\n"
        "• Nima qilinishi kerak?\n"
        "• Qanday formatda yoki talablarda bo'lishi kerak?\n"
        "• <i>Xohlasangiz rasm yoki TZ fayl (PDF/Word/ZIP) izohi bilan ham yuborishingiz mumkin.</i>\n\n"
        "⚠️ <i>Eslatma: Shaxsiy telefon raqam yoki Telegram username yozmang — freelancer bilan muloqot faqat bot orqali amalga oshiriladi!</i>",
        reply_markup=cancel_kb(),
    )


@router.message(NewOrderState.description)
async def client_order_description(message: Message, state: FSMContext):
    """Buyurtma tavsifini (matn, rasm+izoh yoki TZ fayl) qabul qilish va keyingi qadamga o'tkazish."""
    raw_text = (message.text or message.caption or "").strip()
    att_id = ""
    att_type = ""

    if message.photo:
        att_id = message.photo[-1].file_id
        att_type = "photo"
    elif message.document:
        att_id = message.document.file_id
        att_type = "document"

    if not raw_text:
        if att_type == "document":
            doc_name = message.document.file_name or "hujjat"
            desc = f"📎 Texnik topshiriq faylda biriktirilgan ({doc_name})"
        elif att_type == "photo":
            desc = "📎 Loyiha tavsifi biriktirilgan rasmda ko'rsatilgan"
        else:
            await message.answer(
                "⚠️ Iltimos, loyiha tavsifini <b>matn ko'rinishida</b> yozing "
                "(yoki rasm / TZ fayl yuboring):"
            )
            return
    else:
        if len(raw_text) < 3 and not att_id:
            await message.answer("⚠️ Loyiha tavsifi juda qisqa — kamida 3 ta belgidan iborat tavsif yozing:")
            return
        desc = raw_text[:3800]

    await state.update_data(
        description=desc,
        attachment_file_id=att_id,
        attachment_type=att_type,
    )
    await state.set_state(NewOrderState.deadline)
    await message.answer(
        "⏳ <b>Yangi buyurtma yaratish (3/4)</b>\n\n"
        "Ishni bajarish <b>muddatini</b> yozing yoki pastdagi tugmalardan tanlang:\n"
        "<i>Masalan: 1 kun, 5 soat, Ertaga kechgacha, 3 kun ichida</i>",
        reply_markup=deadline_kb(),
    )


@router.message(NewOrderState.deadline)
async def client_order_deadline(message: Message, state: FSMContext):
    """Buyurtma muddatini qabul qilish."""
    deadline = (message.text or message.caption or "").strip()
    if not deadline:
        await message.answer("⚠️ Iltimos, ishni bajarish muddatini yozing (masalan: 3 kun):")
        return
    if deadline.isdigit():
        deadline = f"{deadline} kun"
    if len(deadline) > 100:
        await message.answer("⚠️ Muddatni qisqaroq yozing (maksimal 100 belgi):")
        return

    user = ensure_user(message.from_user)
    min_price = get_int_setting("min_order_price")
    max_price = get_int_setting("max_order_price")

    await state.update_data(deadline=deadline)
    await state.set_state(NewOrderState.price)
    await message.answer(
        f"💵 <b>Yangi buyurtma yaratish (4/4)</b>\n\n"
        f"Buyurtma uchun <b>narxni (so'mda)</b> kiriting:\n"
        f"• Minimal narx: <b>{fmt_money(min_price)}</b>\n"
        f"• Maksimal narx: <b>{fmt_money(max_price)}</b>\n"
        f"• Joriy balansingiz: <b>{fmt_money(user['balance'])}</b> <i>(yetmasa keyinroq to'ldirishingiz mumkin)</i>",
        reply_markup=cancel_kb(),
    )


@router.message(NewOrderState.price)
async def client_order_price(message: Message, state: FSMContext):
    """Buyurtma narxini tekshirib, tasdiqlash oynasini chiqarish (balans yetmasa ham e'lon joylash mumkin)."""
    user = ensure_user(message.from_user)
    min_price = get_int_setting("min_order_price")
    max_price = get_int_setting("max_order_price")
    price = parse_amount(message.text or message.caption)

    if price is None or price < min_price or price > max_price:
        await message.answer(
            f"⚠️ Buyurtma narxi <b>{fmt_money(min_price)}</b> va <b>{fmt_money(max_price)}</b> oralig'ida bo'lishi kerak.\n"
            f"Faqat son kiriting (masalan: <code>50000</code>):"
        )
        return

    await state.update_data(price=price)
    data = await state.get_data()
    await state.set_state(NewOrderState.confirm)

    if user["balance"] >= price:
        pay_note = "🛡 <i>Balansingiz yetarli: tasdiqlasangiz summa xavfsiz hisobda (escrow) band qilinadi va e'lon kanalga chiqadi.</i>"
    else:
        pay_note = (
            f"ℹ️ <i>Hozirgi balansingiz ({fmt_money(user['balance'])}) buyurtma narxidan kam, "
            f"ammo e'lon hoziroq kanalga chiqariladi! Freelancer ishni topshirganda qabul qilish uchun "
            f"ungacha hamyoningizni to'ldirib qo'ying.</i>"
        )

    att_info = (
        "📎 <b>Biriktirma:</b> Fayl/rasm biriktirilgan\n"
        if data.get("attachment_file_id")
        else ""
    )

    await message.answer(
        "📋 <b>Buyurtmani tekshiring va tasdiqlang:</b>\n\n"
        f"📌 <b>Nomi:</b> {esc(data['title'])}\n"
        f"📝 <b>Tavsif:</b>\n{safe_desc_html(data['description'])}\n\n"
        f"{att_info}"
        f"⏳ <b>Muddat:</b> {esc(data['deadline'])}\n"
        f"💵 <b>To'lov summasi:</b> <b>{fmt_money(price)}</b>\n\n"
        f"{pay_note}",
        reply_markup=order_confirm_kb(),
    )


@router.message(NewOrderState.confirm)
async def client_order_confirm_text_hint(message: Message):
    """Tasdiqlash bosqichida matn yozib yuborilsa inline tugmani bosishni eslatadi."""
    await message.answer(
        "👆 Buyurtmani e'lon qilish uchun yuqoridagi <b>«✅ Tasdiqlash va Kanalga chiqarish»</b> tugmasini bosing "
        "(yoki bekor qilish uchun «❌ Bekor qilish»):",
        reply_markup=order_confirm_kb(),
    )


@router.callback_query(F.data == "client:pub_no")
async def cb_client_order_cancel_draft(call: CallbackQuery, state: FSMContext):
    """Yangi buyurtma qoralama holatida bekor qilinsa."""
    await state.clear()
    user = ensure_user(call.from_user)
    await call.answer("Bekor qilindi")
    await call.message.edit_text("❌ Buyurtma yaratish bekor qilindi.")
    await call.message.answer("Asosiy menyu:", reply_markup=main_menu_kb(user))


@router.callback_query(F.data == "client:pub_ok")
async def cb_client_order_publish(call: CallbackQuery, state: FSMContext, bot: Bot):
    """Mijoz buyurtmani tasdiqlaydi -> balansdan pul band qilinadi -> kanalga yuboriladi."""
    data = await state.get_data()
    if not data.get("title") or not data.get("price"):
        await call.answer("Bu qoralama allaqachon yakunlangan yoki eskirgan.", show_alert=True)
        return
    await state.clear()
    user = ensure_user(call.from_user)

    order_id, paid_now, err = await create_order_with_escrow(
        client_id=user["id"],
        title=data["title"],
        description=data["description"],
        deadline=data["deadline"],
        price=data["price"],
        attachment_file_id=data.get("attachment_file_id", ""),
        attachment_type=data.get("attachment_type", ""),
    )
    if err or order_id is None:
        await call.answer(err or "Xatolik", show_alert=True)
        await call.message.answer(err or "Xatolik", reply_markup=main_menu_kb(user))
        return

    await call.answer("Buyurtma yaratildi! ✅")
    order = db_one("SELECT * FROM orders WHERE id=?", (order_id,))
    channel_id = get_setting("channel_id")

    channel_warning = ""
    ok, err_text = await publish_order_to_channel(bot, order_id)
    if not ok:
        bot_uname = get_bot_username()
        channel_warning = (
            "\n\n⚠️ <b>Eslatma:</b> Kanalga avtomatik joylashda xatolik bo'ldi "
            "(bot kanalda Admin qilinmagan bo'lishi mumkin). Admin xabardor qilindi — "
            "muammo tuzatilgach e'lon avtomatik kanalga chiqariladi. "
            "Freelancerlar bot ichidagi «🔍 Ochiq buyurtmalar» bo'limidan ham ko'ra oladi."
        )
        try:
            await notify_all_admins(
                bot,
                f"⚠️ <b>DIQQAT ADMIN!</b>\nBuyurtma #{order_id} yaratildi, lekin <code>{esc(channel_id)}</code> kanaliga yuborib bo'lmadi!\n"
                f"Sabab: <code>{esc(err_text)}</code>\n\n"
                f"Iltimos, @{bot_uname} botini {CHANNEL_LINK} kanaliga <b>Admin</b> qilib qo'shing (xabar joylash va tahrirlash huquqi bilan), "
                f"so'ng Admin paneldagi «📢 Kanalni tekshirish» tugmasini bosing — chiqmay qolgan e'lonlar qayta joylanadi.",
            )
        except Exception as e:
            log.warning("Adminlarga xabar yuborilmadi: %s", e)

    user_after = ensure_user(call.from_user)
    pay_status_line = (
        f"🛡 Band qilingan summa (Escrow): <b>{fmt_money(order['price'])}</b>"
        if paid_now
        else f"💵 Buyurtma narxi: <b>{fmt_money(order['price'])}</b> <i>(balans to'ldirilgach to'lanadi)</i>"
    )
    await call.message.edit_text(
        f"✅ <b>Buyurtma #{order_id} muvaffaqiyatli e'lon qilindi!</b>\n\n"
        f"📌 <b>{esc(order['title'])}</b>\n"
        f"{pay_status_line}\n"
        f"📢 Kanal: {CHANNEL_LINK}"
        f"{channel_warning}",
        disable_web_page_preview=True,
    )
    await call.message.answer(
        "Freelancer buyurtmani olishi va ishni yuklashi bilan sizga xabar keladi.",
        reply_markup=main_menu_kb(user_after),
    )


@menu_router.message(F.text == BTN_MY_ORDERS)
async def show_my_orders(message: Message, state: FSMContext):
    """Foydalanuvchining mijoz va freelancer sifatidagi buyurtmalari ro'yxati."""
    await state.clear()
    user = ensure_user(message.from_user)
    blocked_msg = check_blocked(user)
    if blocked_msg:
        await message.answer(blocked_msg)
        return

    client_orders = db_all(
        "SELECT * FROM orders WHERE client_id=? ORDER BY id DESC LIMIT 12",
        (user["id"],),
    )
    fl_orders = db_all(
        "SELECT * FROM orders WHERE freelancer_id=? ORDER BY id DESC LIMIT 12",
        (user["id"],),
    )

    if not client_orders and not fl_orders:
        await message.answer("📦 Sizda hozircha buyurtmalar mavjud emas.")
        return

    status_icon = {
        "open": "🟢",
        "in_progress": "🛠",
        "delivered": "📤",
        "completed": "✅",
        "cancelled": "❌",
    }

    if client_orders:
        rows = [
            [(f"{status_icon.get(o['status'], '📋')} #{o['id']} {o['title'][:28]} ({fmt_money(o['price'])})", f"ord:view:{o['id']}")]
            for o in client_orders
        ]
        await message.answer("🛒 <b>Men bergan buyurtmalar (Mijoz sifatida):</b>", reply_markup=ikb(*rows))

    if fl_orders:
        rows = [
            [(f"{status_icon.get(o['status'], '📋')} #{o['id']} {o['title'][:28]} ({fmt_money(o['price'])})", f"ord:view:{o['id']}")]
            for o in fl_orders
        ]
        await message.answer("👨‍💻 <b>Men olgan buyurtmalar (Freelancer sifatida):</b>", reply_markup=ikb(*rows))


async def send_order_card(bot: Bot, chat_id: int, user: Any, order_id: int):
    """Buyurtma ma'lumotlarini va foydalanuvchi roliga mos amallar tugmalarini yuboradi."""
    order = db_one("SELECT * FROM orders WHERE id=?", (order_id,))
    if not order:
        await bot.send_message(chat_id, "⚠️ Bunday buyurtma topilmadi.")
        return

    is_client = order["client_id"] == user["id"]
    is_worker = order["freelancer_id"] == user["id"]
    is_adm = is_admin_user(user)
    status = order["status"]

    if not (is_client or is_worker or is_adm) and status != "open":
        await bot.send_message(
            chat_id,
            f"🔒 <b>Buyurtma #{order_id}</b> allaqachon boshqa freelancer tomonidan olingan yoki yakunlangan.",
        )
        return

    fee, net = calc_commission(order["price"])
    escrow_info = (
        "🛡 Band qilingan (Escrow)"
        if order["escrow_paid"]
        else "⏳ Hali band qilinmagan (mijoz ish yakunida to'laydi)"
    )
    lines = [
        f"📋 <b>BUYURTMA #{order['id']}</b>\n",
        f"📌 <b>Nomi:</b> {esc(order['title'])}",
        f"📝 <b>Tavsif:</b>\n{safe_desc_html(order['description'])}\n",
        f"⏳ <b>Muddat:</b> {esc(order['deadline'])}",
        f"💵 <b>Buyurtma summasi:</b> {fmt_money(order['price'])}",
        f"💳 <b>To'lov holati:</b> {escrow_info}",
        f"📍 <b>Holat:</b> {ORDER_STATUS_TEXT.get(status, status)}",
    ]

    if order["freelancer_id"]:
        fl = user_by_id(order["freelancer_id"])
        if fl and (is_client or is_adm):
            lines.append(
                f"👨‍💻 <b>Freelancer darajasi:</b> {format_level_badge(fl)}\n"
                f"⭐ <b>Reytingi:</b> {avg_rating_str(fl)} | Ishlar: {fl['completed_orders']} ta"
            )
    if order["rating"] is not None:
        lines.append(f"⭐ <b>Mijoz bahosi:</b> {'⭐' * order['rating']} ({order['rating']}/5)")

    btn_rows = []

    if is_client:
        if not order["escrow_paid"] and status in ("open", "in_progress", "delivered"):
            btn_rows.append([("🛡 To'lovni hozir band qilish (Escrow)", f"ord:pay_escrow:{order_id}")])
        if status == "open":
            cancel_lbl = (
                "❌ Buyurtmani bekor qilish (pul qaytadi)"
                if order["escrow_paid"]
                else "❌ Buyurtmani bekor qilish"
            )
            btn_rows.append([(cancel_lbl, f"ord:cancel:{order_id}")])
        elif status == "in_progress":
            btn_rows.append([("💬 Freelancerga xabar yozish", f"chat:write:{order_id}")])
        elif status == "delivered":
            btn_rows.append([("✅ Qabul qilish (Pul o'tkazish)", f"ord:accept:{order_id}")])
            btn_rows.append([("👎 Ish yoqmadi (Past baho — 3 kun jazo)", f"ord:dislike:{order_id}")])
            btn_rows.append([("🔁 Qayta ishlashni so'rash", f"ord:rev:{order_id}")])
            btn_rows.append([("💬 Freelancerga xabar yozish", f"chat:write:{order_id}")])
        elif status == "completed" and order["rating"] is None:
            btn_rows.append([("⭐ Freelancerni baholash", f"ord:rate_menu:{order_id}")])

    elif is_worker:
        lines.append(f"💰 <b>Sizga tegadigan sof to'lov:</b> <b>{fmt_money(net)}</b> (komissiya: {fmt_money(fee)})")
        if status == "in_progress":
            btn_rows.append([("📤 Tayyor ishni yuklash", f"ord:deliver:{order_id}")])
            btn_rows.append([("💬 Mijozga xabar yozish", f"chat:write:{order_id}")])
        elif status == "delivered":
            btn_rows.append([("📤 Qayta fayl/qo'shimcha yuklash", f"ord:deliver:{order_id}")])
            btn_rows.append([("💬 Mijozga xabar yozish", f"chat:write:{order_id}")])

    elif status == "open":
        lines.append(f"💰 <b>Siz oladigan sof summa:</b> <b>{fmt_money(net)}</b>")
        if is_user_frozen(user):
            lines.append(
                f"\n❄️ <b>Hisobingiz {fmt_time(user['frozen_until'])} gacha muzlatilgan!</b> "
                f"Hozir buyurtma ololmaysiz."
            )
        elif not user["is_freelancer"]:
            lines.append("\nℹ️ <i>Buyurtmani olish uchun avval Freelancer sifatida ro'yxatdan o'ting:</i>")
            btn_rows.append([("👨‍💻 Freelancer bo'lib ro'yxatdan o'tish", f"fl:reg_for:{order_id}")])
        else:
            btn_rows.append([("🚀 Buyurtmani olish va ishni boshlash", f"ord:take:{order_id}")])

    if "attachment_file_id" in order.keys() and order["attachment_file_id"]:
        try:
            att_cap = f"📎 Buyurtma #{order['id']} bo'yicha biriktirilgan TZ fayl/rasm"
            if order["attachment_type"] == "photo":
                await bot.send_photo(chat_id, order["attachment_file_id"], caption=att_cap)
            else:
                await bot.send_document(chat_id, order["attachment_file_id"], caption=att_cap)
        except Exception as e:
            log.warning("Buyurtma #%s biriktirmasi yuborilmadi: %s", order["id"], e)

    await bot.send_message(
        chat_id,
        "\n".join(lines),
        reply_markup=ikb(*btn_rows) if btn_rows else None,
    )
