"""
Freelancer bo'limi: ro'yxatdan o'tish va profil tahrirlash, Top-10 ishonchli freelancerlar
reyting jadvali, ochiq buyurtmalarni olish, tayyor ishni yuklash va qayta ishlash (tuzatish).
"""

from typing import Any

from aiogram import Bot, F
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from config.settings import CHANNEL_LINK, MAX_ACTIVE_ORDERS_PER_FREELANCER, log
from database.connection import db_all, db_exec, db_one, get_int_setting
from database.queries import (
    cancel_order_and_refund,
    complete_order_and_payout,
    ensure_user,
    lock_escrow_for_order,
    user_by_id,
)
from handlers.client import send_order_card, update_channel_post
from handlers.routers import menu_router, router
from keyboards.buttons import (
    ALL_MENU_BUTTONS,
    BTN_FREELANCER,
    cancel_kb,
    ikb,
    main_menu_kb,
    rating_keyboard,
)
from states.fsm_states import DeliverWorkState, FreelancerRegState, RevisionRequestState
from utils.helpers import (
    avg_rating_str,
    calc_commission,
    check_blocked,
    esc,
    fmt_money,
    fmt_remaining,
    fmt_time,
    format_level_badge,
    format_level_progress,
    get_freelancer_level,
    is_user_frozen,
    notify_all_admins,
    now_ts,
    safe_send,
)


@menu_router.message(F.text == BTN_FREELANCER)
async def freelancer_section(message: Message, state: FSMContext):
    """Freelancer profili, ro'yxatdan o'tish va ochiq buyurtmalarni ko'rish menyusi."""
    await state.clear()
    user = ensure_user(message.from_user)
    blocked_msg = check_blocked(user)
    if blocked_msg:
        await message.answer(blocked_msg)
        return

    if not user["is_freelancer"]:
        await state.set_state(FreelancerRegState.skills)
        await message.answer(
            "👨‍💻 <b>Freelancer sifatida ro'yxatdan o'tish (1/2)</b>\n\n"
            "Mutaxassisligingiz va qo'lingizdan keladigan ishlarni yozing:\n"
            "<i>Masalan: Python dasturlash, Telegram bot, Grafik dizayn, Kopirayting</i>",
            reply_markup=cancel_kb(),
        )
        return

    await send_freelancer_profile(message, user)


async def send_freelancer_profile(target_msg: Message, user: Any):
    """Ro'yxatdan o'tgan freelancerning shaxsiy kabineti."""
    status_line = (
        f"❄️ <b>Muzlatilgan</b> ({fmt_time(user['frozen_until'])} gacha, {fmt_remaining(user['frozen_until'])} qoldi)"
        if is_user_frozen(user)
        else "🟢 <b>Faol (ish olishingiz mumkin)</b>"
    )
    open_count = db_one("SELECT COUNT(*) AS c FROM orders WHERE status='open'")["c"]
    active_count = db_one(
        "SELECT COUNT(*) AS c FROM orders WHERE freelancer_id=? AND status IN ('in_progress', 'delivered')",
        (user["id"],),
    )["c"]

    text = (
        f"👨‍💻 <b>FREELANCER KABINETI</b>\n\n"
        f"👤 Ism: <b>{esc(user['full_name'])}</b>\n"
        f"🏅 Ishonchlilik darajasi: <b>{format_level_badge(user)}</b>\n"
        f"📈 Daraja o'sishi: <code>{format_level_progress(user['trust_points'])}</code>\n"
        f"🛠 Soha: <b>{esc(user['skills'])}</b>\n"
        f"📄 Tajriba/Bio: {esc(user['bio']) or '—'}\n"
        f"⭐ Reyting: <b>{avg_rating_str(user)}</b>\n"
        f"✅ Yakunlangan ishlar: <b>{user['completed_orders']} ta</b>\n"
        f"🔥 Hozirgi faol ishlarim: <b>{active_count} ta</b>\n"
        f"📊 Hisob holati: {status_line}\n"
        f"💰 Yechib olinadigan balans: <b>{fmt_money(user['balance'])}</b>"
    )
    kb = ikb(
        [(f"🔍 Ochiq buyurtmalar ({open_count} ta)", "fl:open_orders")],
        [("🏆 Top Ishonchli Freelancerlar", "fl:leaderboard")],
        [("📢 Vakansiyalar kanali", CHANNEL_LINK)],
        [("✏️ Profil / Sohani tahrirlash", "fl:edit_profile")],
    )
    await target_msg.answer(text, reply_markup=kb)


@router.callback_query(F.data == "fl:leaderboard")
async def cb_freelancer_leaderboard(call: CallbackQuery):
    """Eng yuqori ishonchlilik darajasiga ega Top-10 freelancerlar reytingi."""
    await call.answer()
    top_fls = db_all(
        "SELECT * FROM users WHERE is_freelancer=1 ORDER BY trust_points DESC, completed_orders DESC LIMIT 10"
    )
    if not top_fls:
        await call.message.answer("🏆 Hozircha ro'yxatdan o'tgan freelancerlar yo'q.")
        return

    lines = ["🏆 <b>TOP ISHONCHLI FREELANCERLAR</b>\n"]
    medals = ["🥇", "🥈", "🥉"]
    for idx, fl in enumerate(top_fls, start=1):
        prefix = medals[idx - 1] if idx <= 3 else f"{idx}."
        lvl, title, _, _ = get_freelancer_level(fl["trust_points"])
        lines.append(
            f"{prefix} <b>{esc(fl['full_name'])}</b> — {title} ({lvl}-daraja, {fl['trust_points']} ball)\n"
            f"   🛠 {esc(fl['skills'][:40])} | ✅ {fl['completed_orders']} ta ish | ⭐ {avg_rating_str(fl)}"
        )
    await call.message.answer("\n".join(lines))


@router.callback_query(F.data.startswith("fl:reg_for:"))
async def cb_freelancer_reg_for_order(call: CallbackQuery, state: FSMContext):
    """Kanaldan buyurtma ko'rib kirgan yangi foydalanuvchini tez ro'yxatdan o'tkazib shu buyurtmaga qaytarish."""
    order_id = int(call.data.split(":")[2])
    await call.answer()
    await state.update_data(return_order_id=order_id)
    await state.set_state(FreelancerRegState.skills)
    await call.message.answer(
        "👨‍💻 <b>Freelancer sifatida ro'yxatdan o'tish (1/2)</b>\n\n"
        "Mutaxassisligingizni yozing (masalan: <i>Logo dizayn, SMM, Python bot</i>):",
        reply_markup=cancel_kb(),
    )


@router.callback_query(F.data == "fl:edit_profile")
async def cb_freelancer_edit(call: CallbackQuery, state: FSMContext):
    """Freelancer o'z sohasi va ma'lumotini yangilashi."""
    await call.answer()
    await state.set_state(FreelancerRegState.skills)
    await call.message.answer(
        "✏️ Yangi mutaxassislik / ko'nikmalaringizni yozing:",
        reply_markup=cancel_kb(),
    )


@router.message(FreelancerRegState.skills, F.text)
async def fl_reg_skills(message: Message, state: FSMContext):
    """Freelancer sohasini saqlash."""
    skills = message.text.strip()
    if len(skills) < 3 or len(skills) > 150:
        await message.answer("⚠️ Soha kamida 3 ta va ko'pi bilan 150 ta belgidan iborat bo'lsin:")
        return
    await state.update_data(skills=skills)
    await state.set_state(FreelancerRegState.bio)
    await message.answer(
        "👨‍💻 <b>Freelancer ro'yxatdan o'tish (2/2)</b>\n\n"
        "O'zingiz va tajribangiz haqida qisqacha ma'lumot yozing:\n"
        "<i>Masalan: 2 yillik tajriba, ishlarni o'z vaqtida sifatli topshiraman</i>",
        reply_markup=cancel_kb(),
    )


@router.message(FreelancerRegState.bio, F.text)
async def fl_reg_bio(message: Message, state: FSMContext, bot: Bot):
    """Freelancer ro'yxatdan o'tishni yakunlash."""
    bio = message.text.strip()[:400]
    data = await state.get_data()
    return_order_id = data.get("return_order_id")
    await state.clear()

    db_exec(
        "UPDATE users SET is_freelancer=1, skills=?, bio=? WHERE tg_id=?",
        (data["skills"], bio, message.from_user.id),
    )
    user = ensure_user(message.from_user)
    await message.answer(
        f"🎉 <b>Tabriklaymiz! Freelancer profilingiz faollashtirildi!</b>\n\n"
        f"Endi {CHANNEL_LINK} kanalidagi yoki bot ichidagi buyurtmalarni olib ishlashingiz mumkin.",
        reply_markup=main_menu_kb(user),
        disable_web_page_preview=True,
    )
    if return_order_id:
        await send_order_card(bot, message.chat.id, user, return_order_id)


@router.callback_query(F.data == "fl:open_orders")
async def cb_freelancer_open_orders(call: CallbackQuery):
    """Bot ichida turib ham kanaldagi ochiq buyurtmalarni ko'rish."""
    ensure_user(call.from_user)
    await call.answer()
    orders = db_all("SELECT * FROM orders WHERE status='open' ORDER BY id DESC LIMIT 15")
    if not orders:
        await call.message.answer(
            f"📭 Hozircha ochiq buyurtmalar yo'q.\nYangi buyurtmalarni {CHANNEL_LINK} kanalida kuzatib boring!",
            disable_web_page_preview=True,
        )
        return

    rows = [
        [(f"🆕 #{o['id']} {o['title'][:26]} — {fmt_money(o['price'])}", f"ord:view:{o['id']}")]
        for o in orders
    ]
    await call.message.answer(
        "🟢 <b>Hozirda ochiq turgan buyurtmalar:</b>\nTanlab batafsil ko'ring:",
        reply_markup=ikb(*rows),
    )


# --- Buyurtma amallari (Ko'rish, Olish, Bekor qilish, Yuklash) ---

@router.callback_query(F.data.startswith("ord:"))
async def cb_order_actions(call: CallbackQuery, state: FSMContext, bot: Bot):
    """Buyurtmalar bilan bog'liq barcha inline tugmalarni boshqaradi."""
    parts = call.data.split(":")
    action = parts[1]
    order_id = int(parts[2])

    user = ensure_user(call.from_user)
    if check_blocked(user):
        await call.answer("Hisobingiz bloklangan!", show_alert=True)
        return

    order = db_one("SELECT * FROM orders WHERE id=?", (order_id,))
    if not order:
        await call.answer("Buyurtma topilmadi!", show_alert=True)
        return

    is_client = order["client_id"] == user["id"]
    is_worker = order["freelancer_id"] == user["id"]

    if action == "view":
        await call.answer()
        await send_order_card(bot, call.message.chat.id, user, order_id)

    elif action == "take":
        if not user["is_freelancer"]:
            await call.answer("Avval Freelancer sifatida ro'yxatdan o'ting!", show_alert=True)
            return
        if is_client:
            await call.answer("O'zingiz bergan buyurtmani o'zingiz ololmaysiz!", show_alert=True)
            return
        if is_user_frozen(user):
            await call.answer(
                f"❄️ Hisobingiz muzlatilgan! Qolgan vaqt: {fmt_remaining(user['frozen_until'])}",
                show_alert=True,
            )
            await call.message.answer(
                f"❄️ <b>Siz hozir buyurtma ololmaysiz!</b>\n"
                f"Past baho sababli hisobingiz <b>{fmt_time(user['frozen_until'])}</b> gacha muzlatilgan."
            )
            return

        active_cnt = db_one(
            "SELECT COUNT(*) AS c FROM orders WHERE freelancer_id=? AND status IN ('in_progress', 'delivered')",
            (user["id"],),
        )["c"]
        if active_cnt >= MAX_ACTIVE_ORDERS_PER_FREELANCER:
            await call.answer(
                f"Sizda {active_cnt} ta tugallanmagan ish bor! Avval ularni topshiring.",
                show_alert=True,
            )
            return

        cur = db_exec(
            "UPDATE orders SET status='in_progress', freelancer_id=?, taken_at=? "
            "WHERE id=? AND status='open'",
            (user["id"], now_ts(), order_id),
        )
        if cur.rowcount == 0:
            await call.answer(
                "Kechikdingiz! Buyurtma boshqa freelancer tomonidan olindi yoki yopilgan.",
                show_alert=True,
            )
            return

        await call.answer("Buyurtma sizga biriktirildi! 🚀")
        await update_channel_post(bot, order_id)

        _, net = calc_commission(order["price"])
        await call.message.edit_text(
            f"✅ <b>Buyurtma #{order_id} sizga biriktirildi! Ishni boshlashingiz mumkin.</b>\n\n"
            f"📌 <b>Nomi:</b> {esc(order['title'])}\n"
            f"📝 <b>Tavsif:</b>\n{esc(order['description'])}\n\n"
            f"⏳ <b>Muddat:</b> {esc(order['deadline'])}\n"
            f"💰 <b>Yakunlangach oladigan sof to'lovingiz:</b> <b>{fmt_money(net)}</b>\n\n"
            f"⚠️ <i>Eslatma: Ishni sifatli va o'z vaqtida bajaring. Juda past baho (1-2⭐) hisobingiz 3 kunga muzlatilishiga sabab bo'ladi!</i>",
            reply_markup=ikb(
                [("📤 Tayyor ishni yuklash", f"ord:deliver:{order_id}")],
                [("💬 Mijozga xabar yozish", f"chat:write:{order_id}")],
            ),
        )

        client_row = user_by_id(order["client_id"])
        if client_row:
            await safe_send(
                bot,
                client_row["tg_id"],
                f"🚀 <b>Buyurtma #{order_id} ni freelancer oldi va ishni boshladi!</b>\n\n"
                f"📌 Buyurtma: <b>{esc(order['title'])}</b>\n"
                f"🏅 Freelancer darajasi: <b>{format_level_badge(user)}</b>\n"
                f"🛠 Sohasi: {esc(user['skills'])}\n"
                f"⭐ Reytingi: {avg_rating_str(user)} | Bajarilgan ishlar: {user['completed_orders']} ta\n\n"
                f"Freelancer bilan faqat bot orqali bog'lanishingiz mumkin:",
                reply_markup=ikb([("💬 Freelancerga xabar yozish", f"chat:write:{order_id}")]),
            )

    elif action == "pay_escrow":
        if not is_client:
            await call.answer("Ruxsat yo'q!", show_alert=True)
            return
        ok_lock, err_lock = await lock_escrow_for_order(order_id, user["id"])
        if not ok_lock:
            await call.answer(err_lock, show_alert=True)
            if "yetarli emas" in err_lock:
                await call.message.answer(
                    f"⚠️ <b>{esc(err_lock)}</b>\nKerakli summa: <b>{fmt_money(order['price'])}</b>",
                    reply_markup=ikb([("➕ Balansni to'ldirish", "wal:topup")]),
                )
            return
        await call.answer("To'lov muvaffaqiyatli band qilindi! 🛡")
        await update_channel_post(bot, order_id)
        await call.message.edit_text(
            f"🛡 <b>Buyurtma #{order_id} uchun {fmt_money(order['price'])} xavfsiz hisobda (escrow) band qilindi!</b>"
        )

    elif action == "cancel":
        if not is_client:
            await call.answer("Ruxsat yo'q!", show_alert=True)
            return
        ok, refunded = await cancel_order_and_refund(order_id, ("open",))
        if not ok:
            await call.answer("Buyurtma allaqachon freelancer tomonidan olingan yoki yopilgan!", show_alert=True)
            return
        await call.answer("Buyurtma bekor qilindi")
        await update_channel_post(bot, order_id)
        refund_note = (
            f"\n💵 Band qilingan <b>{fmt_money(order['price'])}</b> elektron balansingizga qaytarildi."
            if refunded
            else ""
        )
        await call.message.edit_text(f"❌ <b>Buyurtma #{order_id} bekor qilindi.</b>{refund_note}")

    elif action == "deliver":
        if not is_worker or order["status"] not in ("in_progress", "delivered"):
            await call.answer("Hozir ish yuklab bo'lmaydi!", show_alert=True)
            return
        await call.answer()
        await state.set_state(DeliverWorkState.file_or_text)
        await state.update_data(order_id=order_id)
        await call.message.answer(
            f"📤 <b>Buyurtma #{order_id} bo'yicha tayyor ishni yuklang:</b>\n\n"
            f"Tayyor natijani <b>fayl (ZIP/RAR/PDF/kod), rasm, video yoki batafsil matn</b> ko'rinishida yuboring.\n"
            f"<i>Agar bir nechta fayl bo'lsa, ularni bitta ZIP arxivga joylab izoh bilan yuboring.</i>",
            reply_markup=cancel_kb(),
        )

    elif action == "accept":
        if not is_client:
            await call.answer("Ruxsat yo'q!", show_alert=True)
            return
        status_code, payload = await complete_order_and_payout(order_id, ("delivered",))
        if status_code == "no_balance":
            await call.answer("Balansingizda mablag' yetarli emas!", show_alert=True)
            await call.message.answer(
                f"⚠️ <b>Ishni qabul qilish va freelancerga to'lov o'tkazish uchun elektron balansingizda mablag' yetarli emas!</b>\n\n"
                f"💵 Buyurtma summasi: <b>{fmt_money(order['price'])}</b>\n"
                f"💳 Hozirgi balansingiz: <b>{fmt_money(user['balance'])}</b>\n\n"
                f"Avval hamyoningizni to'ldiring va so'ngra «✅ Qabul qilish» tugmasini bosing:",
                reply_markup=ikb([("➕ Balansni to'ldirish", "wal:topup")]),
            )
            return
        if status_code != "ok" or payload is None:
            await call.answer("Bu buyurtma allaqachon yakunlangan yoki hali topshirilmagan!", show_alert=True)
            return

        net, fee, _, pts_delta, old_lvl, new_lvl = payload
        await call.answer("Ish qabul qilindi! ✅")

        fl = user_by_id(order["freelancer_id"])
        if fl:
            lvl_up_msg = ""
            if new_lvl > old_lvl:
                lvl_up_msg = (
                    f"\n\n🎊 <b>YANGI DARAJA!</b> Tabriklaymiz, siz <b>{format_level_badge(fl)}</b> maqomiga ko'tarildingiz!"
                )
            await safe_send(
                bot,
                fl["tg_id"],
                f"🎉 <b>Tabriklaymiz! Mijoz #{order_id}-buyurtma ishini qabul qildi!</b>\n\n"
                f"💰 Elektron balansingizga <b>{fmt_money(net)}</b> o'tkazildi (xizmat komissiyasi: {fmt_money(fee)}).\n"
                f"🏅 Ishonchlilik darajangizga <b>+{pts_delta} ball</b> qo'shildi! (Mijoz yuqori baho bersa yana bonus ball qo'shiladi)."
                f"{lvl_up_msg}",
            )

        await call.message.edit_text(
            f"✅ <b>Buyurtma #{order_id} qabul qilindi va to'lov freelancerga o'tkazildi!</b>\n\n"
            f"Endi freelancerning ishiga baho bering:\n"
            f"• 4⭐–5⭐ — freelancerga qo'shimcha <b>ishonchlilik darajasi ballari</b> beradi!\n"
            f"• 1⭐–2⭐ — juda past baho hisoblanadi va freelancer hisobini <b>3 kunga muzlatadi</b>!",
            reply_markup=rating_keyboard(order_id),
        )

    elif action == "rev":
        if not is_client or order["status"] != "delivered":
            await call.answer("Hozir tuzatish so'rab bo'lmaydi!", show_alert=True)
            return
        await call.answer()
        await state.set_state(RevisionRequestState.comment)
        await state.update_data(order_id=order_id)
        await call.message.answer(
            f"🔁 <b>Buyurtma #{order_id} bo'yicha nimani to'g'rilash kerak?</b>\n"
            f"Kamchiliklarni aniq va tushunarli yozib yuboring:",
            reply_markup=cancel_kb(),
        )

    elif action == "dislike":
        if not is_client or order["status"] != "delivered":
            await call.answer("Hozir bu amalni bajarib bo'lmaydi!", show_alert=True)
            return
        freeze_days = get_int_setting("freeze_days")
        await call.answer()
        await call.message.answer(
            f"⚠️ <b>Diqqat! Qoidalarga ko'ra («Ish yoqmadi / Past baho»):</b>\n\n"
            f"• Freelancerga past baho (1⭐ yoki 2⭐) qo'yiladi va uning hisobi <b>{freeze_days} kunga muzlatiladi</b> "
            f"({freeze_days} kun ishlay olmaydi va pul yecha olmaydi).\n"
            f"• Mijozga buyurtma puli qaytarilmaydi.\n\n"
            f"Past bahoni tanlang (yoki avval «🔁 Qayta ishlashni so'rash» orqali tuzatish so'rashingiz mumkin):",
            reply_markup=ikb(
                [("⭐ (1) Juda yomon — 3 kun muzlatish", f"dislike_confirm:{order_id}:1")],
                [("⭐⭐ (2) Qoniqarsiz — 3 kun muzlatish", f"dislike_confirm:{order_id}:2")],
                [("🔙 Orqaga", f"ord:view:{order_id}")],
            ),
        )

    elif action == "rate_menu":
        if not is_client or order["status"] != "completed" or order["rating"] is not None:
            await call.answer("Allaqachon baholangan yoki baholab bo'lmaydi!", show_alert=True)
            return
        await call.answer()
        await call.message.answer(
            f"⭐ <b>Buyurtma #{order_id} bo'yicha freelancerni baholang:</b>",
            reply_markup=rating_keyboard(order_id),
        )


@router.message(DeliverWorkState.file_or_text)
async def freelancer_upload_work(message: Message, state: FSMContext, bot: Bot):
    """Freelancer yuklagan tayyor ishni mijozga bot orqali xavfsiz yetkazib beradi."""
    if message.text in ALL_MENU_BUTTONS:
        await state.clear()
        return

    data = await state.get_data()
    order_id = data["order_id"]
    user = ensure_user(message.from_user)
    order = db_one("SELECT * FROM orders WHERE id=?", (order_id,))

    if not order or order["freelancer_id"] != user["id"] or order["status"] not in ("in_progress", "delivered"):
        await state.clear()
        await message.answer("⚠️ Bu buyurtmaga hozir ish yuklab bo'lmaydi.", reply_markup=main_menu_kb(user))
        return

    if not (message.document or message.photo or message.video or message.audio or message.text):
        await message.answer("⚠️ Iltimos, tayyor ishni fayl, rasm, video yoki matn ko'rinishida yuboring:")
        return

    client = user_by_id(order["client_id"])
    if not client:
        await state.clear()
        await message.answer("⚠️ Mijoz topilmadi.", reply_markup=main_menu_kb(user))
        return

    try:
        await bot.send_message(
            client["tg_id"],
            f"📤 <b>Buyurtma #{order_id} ({esc(order['title'])}) bo'yicha freelancer tayyor ishni yukladi!</b>\n"
            f"Quyidagi xabarda topshirilgan ish bilan tanishing:",
        )
        await message.copy_to(client["tg_id"])
    except Exception as e:
        log.error("Tayyor ish mijozga yetkazilmadi (#%s): %s", order_id, e)
        await message.answer(
            "⚠️ Xatolik: Mijoz botni bloklagan bo'lishi mumkin. Admin (@tradecoder_997) ga xabar berildi."
        )
        await notify_all_admins(
            bot,
            f"⚠️ Buyurtma #{order_id}: Freelancer ish yukladi, lekin mijozga yuborib bo'lmadi ({esc(e)}).",
        )
        return

    db_exec(
        "INSERT INTO deliveries (order_id, chat_id, message_id, created_at) VALUES (?, ?, ?, ?)",
        (order_id, message.chat.id, message.message_id, now_ts()),
    )
    db_exec(
        "UPDATE orders SET status='delivered', delivered_at=? WHERE id=?",
        (now_ts(), order_id),
    )
    await state.clear()

    await message.answer(
        f"✅ <b>Tayyor ish mijozga muvaffaqiyatli yuborildi! (Buyurtma #{order_id})</b>\n"
        f"Mijoz ishni ko'rib «✅ Qabul qilish» tugmasini bosishi bilan pullar balansingizga tushadi.",
        reply_markup=main_menu_kb(user),
    )

    await safe_send(
        bot,
        client["tg_id"],
        f"🔎 <b>Buyurtma #{order_id} natijasini tekshirib qaror qabul qiling:</b>\n\n"
        f"• <b>✅ Qabul qilish</b> — ish ma'qul bo'lsa bosing, pul freelancer hisobiga o'tadi.\n"
        f"• <b>🔁 Qayta ishlashni so'rash</b> — kamchilik bo'lsa freelancerga tuzatishga qaytaring.\n"
        f"• <b>👎 Ish yoqmadi (Past baho)</b> — freelancer 3 kunga muzlatiladi (mijozga pul qaytarilmaydi).",
        reply_markup=ikb(
            [("✅ Qabul qilish", f"ord:accept:{order_id}")],
            [("🔁 Qayta ishlashni so'rash", f"ord:rev:{order_id}")],
            [("👎 Ish yoqmadi (Past baho — 3 kun jazo)", f"ord:dislike:{order_id}")],
            [("💬 Freelancerga xabar yozish", f"chat:write:{order_id}")],
        ),
    )


@router.message(RevisionRequestState.comment, F.text)
async def client_send_revision_request(message: Message, state: FSMContext, bot: Bot):
    """Mijoz yozgan tuzatish izohini freelancerga yuboradi va buyurtmani in_progress ga qaytaradi."""
    data = await state.get_data()
    order_id = data["order_id"]
    await state.clear()
    user = ensure_user(message.from_user)

    cur = db_exec(
        "UPDATE orders SET status='in_progress' WHERE id=? AND client_id=? AND status='delivered'",
        (order_id, user["id"]),
    )
    if cur.rowcount == 0:
        await message.answer("⚠️ Hozir qayta ishlashga yuborib bo'lmaydi.", reply_markup=main_menu_kb(user))
        return

    order = db_one("SELECT * FROM orders WHERE id=?", (order_id,))
    fl = user_by_id(order["freelancer_id"])
    await message.answer(
        f"🔁 <b>Tuzatish so'rovingiz freelancerga yuborildi (Buyurtma #{order_id}).</b>",
        reply_markup=main_menu_kb(user),
    )
    if fl:
        await safe_send(
            bot,
            fl["tg_id"],
            f"🔁 <b>Buyurtma #{order_id} bo'yicha mijoz qayta ishlashni (tuzatishni) so'radi:</b>\n\n"
            f"📝 <b>Mijoz izohi:</b>\n{esc(message.text)}\n\n"
            f"Kamchiliklarni bartaraf etib qayta yuklang:",
            reply_markup=ikb(
                [("📤 Qayta ishlangan natijani yuklash", f"ord:deliver:{order_id}")],
                [("💬 Mijozga xabar yozish", f"chat:write:{order_id}")],
            ),
        )
