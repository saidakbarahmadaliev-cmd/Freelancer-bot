"""
Admin bo'limi: umumiy statistika, to'lov cheklarini tasdiqlash/rad etish, pul yechish so'rovlari,
foydalanuvchi qidirish va balans/muzlatish/bloklash boshqaruvi, buyurtmalar nazorati,
tizim sozlamalari, adminlar boshqaruvi, kanal tekshiruvi va ommaviy e'lon (broadcast).
"""

import asyncio
from typing import Any

from aiogram import Bot, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from config.settings import CHANNEL_LINK, SUPER_ADMIN_USERNAMES, get_bot_username, log
from database.connection import (
    db_all,
    db_exec,
    db_one,
    get_int_setting,
    get_setting,
    set_setting,
)
from database.queries import (
    admin_adjust_balance,
    approve_topup,
    cancel_order_and_refund,
    complete_order_and_payout,
    ensure_user,
    find_user_by_query,
    reject_withdraw_request,
    user_by_id,
)
from handlers.client import republish_pending_orders, update_channel_post
from handlers.routers import menu_router, router
from keyboards.buttons import (
    ALL_MENU_BUTTONS,
    BTN_ADMIN_PANEL,
    ORDER_STATUS_TEXT,
    admin_panel_kb,
    cancel_kb,
    ikb,
    main_menu_kb,
)
from states.fsm_states import AdminActionState
from utils.helpers import (
    avg_rating_str,
    esc,
    fmt_money,
    fmt_remaining,
    fmt_time,
    format_level_badge,
    is_admin_user,
    is_user_frozen,
    now_ts,
    parse_amount,
    safe_send,
)


async def get_admin_stats_text() -> str:
    """Admin panel bosh sahifasi va statistika matni."""
    ts = now_ts()
    total_users = db_one("SELECT COUNT(*) AS c FROM users")["c"]
    total_fl = db_one("SELECT COUNT(*) AS c FROM users WHERE is_freelancer=1")["c"]
    frozen_fl = db_one("SELECT COUNT(*) AS c FROM users WHERE frozen_until > ?", (ts,))["c"]

    ord_open = db_one("SELECT COUNT(*) AS c FROM orders WHERE status='open'")["c"]
    ord_prog = db_one("SELECT COUNT(*) AS c FROM orders WHERE status='in_progress'")["c"]
    ord_deliv = db_one("SELECT COUNT(*) AS c FROM orders WHERE status='delivered'")["c"]
    ord_comp = db_one("SELECT COUNT(*) AS c FROM orders WHERE status='completed'")["c"]
    ord_canc = db_one("SELECT COUNT(*) AS c FROM orders WHERE status='cancelled'")["c"]

    user_balances = db_one("SELECT COALESCE(SUM(balance), 0) AS s FROM users")["s"]
    escrow_sum = db_one(
        "SELECT COALESCE(SUM(price), 0) AS s FROM orders WHERE escrow_paid=1 AND status IN ('open','in_progress','delivered')"
    )["s"]
    unpaid_orders_sum = db_one(
        "SELECT COALESCE(SUM(price), 0) AS s FROM orders WHERE escrow_paid=0 AND status IN ('open','in_progress','delivered')"
    )["s"]
    commission_earned = db_one(
        "SELECT COALESCE(SUM(amount), 0) AS s FROM transactions WHERE tx_type='commission'"
    )["s"]

    return (
        "🔐 <b>ADMIN BOSHQARUV PANELI</b>\n\n"
        f"👥 <b>Foydalanuvchilar:</b> {total_users} ta (shundan Freelancerlar: {total_fl} ta)\n"
        f"❄️ <b>Muzlatilgan freelancerlar:</b> {frozen_fl} ta\n\n"
        f"📦 <b>Buyurtmalar holati:</b>\n"
        f"  • 🟢 Ochiq: {ord_open} ta\n"
        f"  • 🛠 Jarayonda: {ord_prog} ta\n"
        f"  • 📤 Topshirilgan: {ord_deliv} ta\n"
        f"  • ✅ Yakunlangan: {ord_comp} ta\n"
        f"  • ❌ Bekor qilingan: {ord_canc} ta\n\n"
        f"💰 <b>Moliyaviy ko'rsatkichlar:</b>\n"
        f"  • Foydalanuvchilar elektron balansi: <b>{fmt_money(user_balances)}</b>\n"
        f"  • Escrow'da band pullar: <b>{fmt_money(escrow_sum)}</b>\n"
        f"  • Balanssiz ochilgan (kutilayotgan) buyurtmalar: <b>{fmt_money(unpaid_orders_sum)}</b>\n"
        f"  • Platforma sof komissiya daromadi: <b>{fmt_money(commission_earned)}</b>\n\n"
        f"💳 <b>Joriy qabul kartasi:</b> <code>{esc(get_setting('card_number'))}</code> ({esc(get_setting('card_owner'))})"
    )


@menu_router.message(Command("admin"))
@menu_router.message(F.text == BTN_ADMIN_PANEL)
async def open_admin_panel(message: Message, state: FSMContext):
    """Admin panelga kirish (/admin yoki menyudagi 🔐 Admin panel tugmasi orqali)."""
    await state.clear()
    user = ensure_user(message.from_user)
    if not is_admin_user(user):
        await message.answer("🚫 Sizda Admin panelga kirish huquqi yo'q.")
        return
    await message.answer(await get_admin_stats_text(), reply_markup=admin_panel_kb())


async def mark_admin_card_done(call: CallbackQuery, result_note: str):
    """Chek yoki pul yechish xabaridagi tugmalarni olib tashlab natijani yozib qo'yadi."""
    orig = call.message.html_text or ""
    try:
        if call.message.photo or call.message.document:
            await call.message.edit_caption(caption=f"{orig}\n\n{result_note}", reply_markup=None)
        else:
            await call.message.edit_text(text=f"{orig}\n\n{result_note}", reply_markup=None)
    except Exception as e:
        log.warning("Admin xabari tahrirlanmadi: %s", e)


def render_admin_user_card(u: Any) -> tuple[str, InlineKeyboardMarkup]:
    """Admin uchun tanlangan foydalanuvchining barcha ma'lumotlari va boshqaruv tugmalarini qaytaradi."""
    frozen = is_user_frozen(u)
    status_str = f"❄️ Muzlatilgan ({fmt_time(u['frozen_until'])} gacha)" if frozen else "🟢 Faol"
    if u["is_blocked"]:
        status_str = "🚫 Bloklangan"

    text = (
        f"👤 <b>FOYDALANUVCHI KARTASI #{u['id']}</b>\n\n"
        f"🏷 Ism: <b>{esc(u['full_name'])}</b>\n"
        f"🔗 Username: {('@' + esc(u['username'])) if u['username'] else '—'}\n"
        f"🆔 Telegram ID: <code>{u['tg_id']}</code>\n"
        f"💰 Elektron balans: <b>{fmt_money(u['balance'])}</b>\n"
        f"👨‍💻 Freelancermi: {'Ha (' + esc(u['skills']) + ')' if u['is_freelancer'] else 'Yoq'}\n"
        f"🏅 Ishonchlilik darajasi: <b>{format_level_badge(u)}</b>\n"
        f"⭐ Reyting: {avg_rating_str(u)} | Ishlar: {u['completed_orders']} ta\n"
        f"⚠️ Jazo olganlar soni: {u['freeze_count']} marta\n"
        f"📍 Holat: <b>{status_str}</b>"
    )
    rows = [
        [
            ("➕ Pul qo'shish", f"adm:bal_add:{u['id']}"),
            ("➖ Pul ayirish", f"adm:bal_sub:{u['id']}"),
        ],
        [
            ("☀️ Muzdan chiqarish", f"adm:unfreeze:{u['id']}")
            if frozen
            else ("❄️ 3 kunga muzlatish", f"adm:freeze3:{u['id']}"),
            ("❄️ Custom kun muzlatish", f"adm:freeze_custom:{u['id']}"),
        ],
        [
            ("✅ Blokdan chiqarish", f"adm:unblock:{u['id']}")
            if u["is_blocked"]
            else ("🚫 Bloklash", f"adm:block:{u['id']}"),
        ],
        [("🔙 Admin panelga qaytish", "adm:home")],
    ]
    return text, ikb(*rows)


@router.callback_query(F.data.startswith("adm:"))
async def cb_admin_router(call: CallbackQuery, state: FSMContext, bot: Bot):
    """Admin paneldagi barcha tugmalar va boshqaruv amallarini bajaradi."""
    admin = ensure_user(call.from_user)
    if not is_admin_user(admin):
        await call.answer("Ruxsat yo'q!", show_alert=True)
        return

    parts = call.data.split(":")
    action = parts[1]

    if action in ("home", "stats"):
        await state.clear()
        await call.answer()
        text = await get_admin_stats_text()
        try:
            await call.message.edit_text(text, reply_markup=admin_panel_kb())
        except Exception:
            await call.message.answer(text, reply_markup=admin_panel_kb())

    elif action == "topups_list":
        await call.answer()
        rows = db_all("SELECT * FROM topups WHERE status='pending' ORDER BY id ASC LIMIT 10")
        if not rows:
            await call.message.answer("📥 Kutilayotgan balans to'ldirish so'rovlari yo'q.")
            return
        for t in rows:
            u = user_by_id(t["user_id"])
            uname = f"@{esc(u['username'])}" if u and u["username"] else "—"
            cap = (
                f"📥 <b>To'ldirish so'rovi #{t['id']}</b>\n"
                f"👤 {esc(u['full_name'] if u else '?')} ({uname}) | ID: <code>{u['tg_id'] if u else 0}</code>\n"
                f"💵 Summa: <b>{fmt_money(t['amount'])}</b>\n"
                f"🕒 {fmt_time(t['created_at'])}"
            )
            mk = ikb([
                ("✅ Tasdiqlash", f"adm:topup:ok:{t['id']}"),
                ("❌ Rad etish", f"adm:topup:no:{t['id']}"),
            ])
            try:
                if t["receipt_type"] == "photo":
                    await bot.send_photo(call.message.chat.id, t["receipt_file_id"], caption=cap, reply_markup=mk)
                else:
                    await bot.send_document(call.message.chat.id, t["receipt_file_id"], caption=cap, reply_markup=mk)
            except Exception:
                await call.message.answer(cap, reply_markup=mk)

    elif action == "topup":
        decision, topup_id = parts[2], int(parts[3])
        if decision == "ok":
            t = await approve_topup(topup_id, admin["id"])
            if not t:
                await call.answer("Bu so'rov allaqachon ko'rib chiqilgan!", show_alert=True)
                return
            await call.answer("Tasdiqlandi! ✅")
            await mark_admin_card_done(call, f"✅ <b>Tasdiqlandi</b> — Admin: {esc(admin['full_name'])}")
            u = user_by_id(t["user_id"])
            if u:
                await safe_send(
                    bot,
                    u["tg_id"],
                    f"✅ <b>Elektron balansingiz {fmt_money(t['amount'])} ga to'ldirildi!</b>\n"
                    f"Joriy balansingiz: <b>{fmt_money(u['balance'])}</b>",
                )
        else:
            cur = db_exec(
                "UPDATE topups SET status='rejected', processed_by=?, processed_at=? WHERE id=? AND status='pending'",
                (admin["id"], now_ts(), topup_id),
            )
            if cur.rowcount == 0:
                await call.answer("Allaqachon ko'rib chiqilgan!", show_alert=True)
                return
            t = db_one("SELECT * FROM topups WHERE id=?", (topup_id,))
            await call.answer("Rad etildi ❌")
            await mark_admin_card_done(call, f"❌ <b>Rad etildi</b> — Admin: {esc(admin['full_name'])}")
            u = user_by_id(t["user_id"]) if t else None
            if u:
                await safe_send(
                    bot,
                    u["tg_id"],
                    f"❌ <b>Balans to'ldirish so'rovingiz (#{topup_id}) rad etildi.</b>\n"
                    f"Savollar bo'yicha admin: @tradecoder_997",
                )

    elif action == "wds_list":
        await call.answer()
        rows = db_all("SELECT * FROM withdrawals WHERE status='pending' ORDER BY id ASC LIMIT 10")
        if not rows:
            await call.message.answer("📤 Kutilayotgan pul yechish so'rovlari yo'q.")
            return
        for w in rows:
            u = user_by_id(w["user_id"])
            uname = f"@{esc(u['username'])}" if u and u["username"] else "—"
            await call.message.answer(
                f"📤 <b>Yechish so'rovi #{w['id']}</b>\n"
                f"👤 {esc(u['full_name'] if u else '?')} ({uname}) | ID: <code>{u['tg_id'] if u else 0}</code>\n"
                f"💵 Summa: <b>{fmt_money(w['amount'])}</b>\n"
                f"💳 Karta: <code>{esc(w['card_info'])}</code>\n"
                f"🕒 {fmt_time(w['created_at'])}",
                reply_markup=ikb([
                    ("✅ To'landi", f"adm:wd:paid:{w['id']}"),
                    ("❌ Rad etish", f"adm:wd:no:{w['id']}"),
                ]),
            )

    elif action == "wd":
        decision, wd_id = parts[2], int(parts[3])
        if decision == "paid":
            cur = db_exec(
                "UPDATE withdrawals SET status='paid', processed_by=?, processed_at=? WHERE id=? AND status='pending'",
                (admin["id"], now_ts(), wd_id),
            )
            if cur.rowcount == 0:
                await call.answer("Allaqachon ko'rib chiqilgan!", show_alert=True)
                return
            w = db_one("SELECT * FROM withdrawals WHERE id=?", (wd_id,))
            await call.answer("To'landi deb belgilandi! ✅")
            await mark_admin_card_done(call, f"✅ <b>Kartaga to'lab berildi</b> — Admin: {esc(admin['full_name'])}")
            u = user_by_id(w["user_id"]) if w else None
            if u:
                await safe_send(
                    bot,
                    u["tg_id"],
                    f"✅ <b>Pul yechish so'rovingiz (#{wd_id}) bajarildi!</b>\n"
                    f"💵 <b>{fmt_money(w['amount'])}</b> ko'rsatilgan kartangizga o'tkazildi.",
                )
        else:
            w = await reject_withdraw_request(wd_id, admin["id"])
            if not w:
                await call.answer("Allaqachon ko'rib chiqilgan!", show_alert=True)
                return
            await call.answer("Rad etildi, pul balansga qaytdi")
            await mark_admin_card_done(
                call,
                f"❌ <b>Rad etildi (pul balansga qaytdi)</b> — Admin: {esc(admin['full_name'])}",
            )
            u = user_by_id(w["user_id"])
            if u:
                await safe_send(
                    bot,
                    u["tg_id"],
                    f"❌ <b>Pul yechish so'rovingiz (#{wd_id}) rad etildi.</b>\n"
                    f"💵 <b>{fmt_money(w['amount'])}</b> elektron balansingizga qaytarildi.",
                )

    elif action == "user_search":
        await call.answer()
        await state.set_state(AdminActionState.search_user)
        await call.message.answer(
            "🔍 Foydalanuvchining <b>@username</b>'ini yoki <b>Telegram ID</b> raqamini yuboring:",
            reply_markup=cancel_kb(),
        )

    elif action == "uview":
        uid = int(parts[2])
        u = user_by_id(uid)
        await call.answer()
        if u:
            text, mk = render_admin_user_card(u)
            await call.message.edit_text(text, reply_markup=mk)

    elif action in ("bal_add", "bal_sub"):
        uid = int(parts[2])
        mode = "add" if action == "bal_add" else "sub"
        await call.answer()
        await state.set_state(AdminActionState.balance_delta)
        await state.update_data(target_uid=uid, mode=mode)
        verb = "qo'shmoqchi" if mode == "add" else "ayirmoqchi"
        await call.message.answer(
            f"💳 Foydalanuvchi balansiga qancha elektron pul <b>{verb}siz</b>? Summani yozing:",
            reply_markup=cancel_kb(),
        )

    elif action == "freeze3":
        uid = int(parts[2])
        days = get_int_setting("freeze_days")
        until = now_ts() + days * 86400
        db_exec("UPDATE users SET frozen_until=?, freeze_count=freeze_count+1 WHERE id=?", (until, uid))
        u = user_by_id(uid)
        await call.answer(f"{days} kunga muzlatildi ❄️")
        if u:
            await safe_send(bot, u["tg_id"], f"❄️ Admin tomonidan hisobingiz <b>{fmt_time(until)}</b> gacha muzlatildi.")
            text, mk = render_admin_user_card(u)
            await call.message.edit_text(text, reply_markup=mk)

    elif action == "freeze_custom":
        uid = int(parts[2])
        await call.answer()
        await state.set_state(AdminActionState.freeze_days)
        await state.update_data(target_uid=uid)
        await call.message.answer(
            "❄️ Foydalanuvchini <b>necha kunga</b> muzlatmoqchisiz? Kun sonini yozing:",
            reply_markup=cancel_kb(),
        )

    elif action == "unfreeze":
        uid = int(parts[2])
        db_exec("UPDATE users SET frozen_until=0 WHERE id=?", (uid,))
        u = user_by_id(uid)
        await call.answer("Muzlatish olib tashlandi! ☀️")
        if u:
            await safe_send(
                bot,
                u["tg_id"],
                "☀️ <b>Xushxabar!</b> Hisobingizdagi muzlatish cheklovi admin tomonidan olib tashlandi.",
            )
            text, mk = render_admin_user_card(u)
            await call.message.edit_text(text, reply_markup=mk)

    elif action in ("block", "unblock"):
        uid = int(parts[2])
        u = user_by_id(uid)
        if u and (u["username"] or "").lower() in SUPER_ADMIN_USERNAMES:
            await call.answer("Super adminni bloklab bo'lmaydi!", show_alert=True)
            return
        val = 1 if action == "block" else 0
        db_exec("UPDATE users SET is_blocked=? WHERE id=?", (val, uid))
        u = user_by_id(uid)
        await call.answer("Holat o'zgartirildi!")
        if u:
            text, mk = render_admin_user_card(u)
            await call.message.edit_text(text, reply_markup=mk)

    elif action == "frozen_list":
        await call.answer()
        rows = db_all("SELECT * FROM users WHERE frozen_until > ? ORDER BY frozen_until DESC LIMIT 20", (now_ts(),))
        if not rows:
            await call.message.answer("☀️ Hozirda muzlatilgan freelancerlar yo'q.")
            return
        kb_rows = [
            [(f"❄️ {u['full_name'][:22]} ({fmt_remaining(u['frozen_until'])})", f"adm:uview:{u['id']}")]
            for u in rows
        ]
        kb_rows.append([("🔙 Orqaga", "adm:home")])
        await call.message.edit_text("❄️ <b>Muzlatilgan foydalanuvchilar ro'yxati:</b>", reply_markup=ikb(*kb_rows))

    elif action == "orders_list":
        await call.answer()
        orders = db_all("SELECT * FROM orders ORDER BY id DESC LIMIT 15")
        if not orders:
            await call.message.answer("📦 Hozircha tizimda buyurtmalar yo'q.")
            return
        kb_rows = [
            [(f"#{o['id']} [{o['status']}] {o['title'][:22]} — {fmt_money(o['price'])}", f"adm:ord_view:{o['id']}")]
            for o in orders
        ]
        kb_rows.append([("🔙 Orqaga", "adm:home")])
        await call.message.edit_text(
            "📦 <b>So'nggi 15 ta buyurtma (boshqarish uchun tanlang):</b>",
            reply_markup=ikb(*kb_rows),
        )

    elif action == "ord_view":
        oid = int(parts[2])
        o = db_one("SELECT * FROM orders WHERE id=?", (oid,))
        await call.answer()
        if not o:
            return
        cl = user_by_id(o["client_id"])
        fl = user_by_id(o["freelancer_id"]) if o["freelancer_id"] else None
        fl_info = (
            f"{esc(fl['full_name'])} — {format_level_badge(fl)} (ID: <code>{fl['tg_id']}</code>)"
            if fl
            else "Hali olinmagan"
        )
        escrow_adm_txt = "🛡 Band qilingan (Escrow)" if o["escrow_paid"] else "⏳ Hali band qilinmagan"
        text = (
            f"📦 <b>ADMIN: BUYURTMA #{o['id']}</b>\n\n"
            f"📌 Nomi: <b>{esc(o['title'])}</b>\n"
            f"📝 Tavsif: {esc(o['description'])}\n"
            f"⏳ Muddat: {esc(o['deadline'])}\n"
            f"💵 Narx: <b>{fmt_money(o['price'])}</b>\n"
            f"💳 To'lov holati: <b>{escrow_adm_txt}</b>\n"
            f"📍 Holat: <b>{ORDER_STATUS_TEXT.get(o['status'], o['status'])}</b>\n\n"
            f"👤 Mijoz: {esc(cl['full_name'] if cl else '?')} (ID: <code>{cl['tg_id'] if cl else 0}</code>)\n"
            f"👨‍💻 Freelancer: {fl_info}"
        )
        kb_rows = []
        if o["status"] in ("open", "in_progress", "delivered"):
            kb_rows.append([("↩️ Majburiy bekor qilish (Mijozga pul qaytadi)", f"adm:ord_refund:{oid}")])
        if o["status"] in ("in_progress", "delivered") and o["freelancer_id"]:
            kb_rows.append([("💸 Majburiy yakunlash (Freelancerga to'lash)", f"adm:ord_pay:{oid}")])
        kb_rows.append([("🔙 Buyurtmalar ro'yxatiga", "adm:orders_list")])
        await call.message.edit_text(text, reply_markup=ikb(*kb_rows))

    elif action == "ord_refund":
        oid = int(parts[2])
        o = db_one("SELECT * FROM orders WHERE id=?", (oid,))
        ok, refunded = await cancel_order_and_refund(oid, ("open", "in_progress", "delivered"))
        if not ok:
            await call.answer("Bekor qilib bo'lmadi!", show_alert=True)
            return
        await call.answer("Buyurtma bekor qilindi!")
        await update_channel_post(bot, oid)
        if o:
            cl = user_by_id(o["client_id"])
            if cl:
                ref_msg = f" va {fmt_money(o['price'])} balansingizga qaytarildi" if refunded else ""
                await safe_send(bot, cl["tg_id"], f"⚖️ Admin qarori bilan buyurtma #{oid} bekor qilindi{ref_msg}.")
            if o["freelancer_id"]:
                fl = user_by_id(o["freelancer_id"])
                if fl:
                    await safe_send(bot, fl["tg_id"], f"⚖️ Admin qarori bilan buyurtma #{oid} bekor qilindi.")
        await call.message.edit_text(f"✅ Buyurtma #{oid} bekor qilindi.", reply_markup=admin_panel_kb())

    elif action == "ord_pay":
        oid = int(parts[2])
        o = db_one("SELECT * FROM orders WHERE id=?", (oid,))
        status_code, payload = await complete_order_and_payout(oid, ("in_progress", "delivered"))
        if status_code == "no_balance":
            await call.answer(
                "Mijoz balansida pul yo'q (escrow to'lanmagan)! Avval mijoz balansini to'ldiring.",
                show_alert=True,
            )
            return
        if status_code != "ok" or payload is None:
            await call.answer("Yakunlab bo'lmadi!", show_alert=True)
            return
        net = payload[0]
        await call.answer("Pul freelancerga o'tkazildi!")
        if o and o["freelancer_id"]:
            fl = user_by_id(o["freelancer_id"])
            if fl:
                await safe_send(
                    bot,
                    fl["tg_id"],
                    f"⚖️ Admin qarori bilan buyurtma #{oid} yakunlandi va {fmt_money(net)} balansingizga tushdi.",
                )
        await call.message.edit_text(
            f"✅ Buyurtma #{oid} majburiy yakunlandi, pul freelancerga o'tdi.",
            reply_markup=admin_panel_kb(),
        )

    elif action == "settings":
        await call.answer()
        await show_settings_panel(call.message)

    elif action == "set":
        key = parts[2]
        prompts = {
            "card_number": "💳 Mijozlar pul o'tkazadigan yangi <b>plastik karta raqamini</b> yozing:",
            "card_owner": "👤 Karta egasining <b>Ism va Familiyasini</b> yozing:",
            "commission_percent": "📊 Platforma <b>komissiya foizini</b> kiriting (0 dan 50 gacha butun son):",
            "min_order_price": "💵 Minimal buyurtma narxini so'mda kiriting:",
            "min_topup": "➕ Minimal balans to'ldirish summasini so'mda kiriting:",
            "min_withdraw": "📤 Minimal pul yechish summasini so'mda kiriting:",
            "freeze_days": "❄️ Past baho uchun muzlatish muddatini (kunda, masalan: 3) kiriting:",
            "channel_id": "📢 Buyurtmalar kanali username'ini (@freelancer_vakansiya) yoki ID'sini kiriting:",
        }
        await call.answer()
        await state.set_state(AdminActionState.edit_setting)
        await state.update_data(setting_key=key)
        await call.message.answer(prompts.get(key, "Yangi qiymatni kiriting:"), reply_markup=cancel_kb())

    elif action == "admins":
        await call.answer()
        admins = db_all("SELECT * FROM users WHERE is_admin=1")
        pendings = db_all("SELECT * FROM pending_admins")
        lines = ["👑 <b>Tizim Adminlari:</b>\n"]
        for a in admins:
            tag = f"@{esc(a['username'])}" if a["username"] else f"ID:{a['tg_id']}"
            lines.append(f"• <b>{esc(a['full_name'])}</b> ({tag})")
        for p in pendings:
            lines.append(f"• @{esc(p['username'])} <i>(botga /start bosishi kutilmoqda)</i>")
        kb_rows = [
            [("➕ Yangi admin qo'shish", "adm:add_admin")],
            [("🔙 Orqaga", "adm:home")],
        ]
        await call.message.edit_text("\n".join(lines), reply_markup=ikb(*kb_rows))

    elif action == "add_admin":
        await call.answer()
        await state.set_state(AdminActionState.add_admin)
        await call.message.answer(
            "👑 Yangi adminning <b>@username</b>'ini yoki <b>Telegram ID</b> raqamini yozing:",
            reply_markup=cancel_kb(),
        )

    elif action == "check_channel":
        channel_id = get_setting("channel_id")
        try:
            me = await bot.get_me()
            chat = await bot.get_chat(channel_id)
            member = await bot.get_chat_member(channel_id, me.id)
            await call.answer("Kanal tekshirildi!")
            is_admin = member.status in ("administrator", "creator")
            repub_line = ""
            if is_admin:
                ok_cnt, fail_cnt, last_err = await republish_pending_orders(bot)
                if ok_cnt or fail_cnt:
                    repub_line = f"\n\n🔁 Chiqmay qolgan e'lonlar: <b>{ok_cnt}</b> ta joylandi"
                    if fail_cnt:
                        repub_line += f", <b>{fail_cnt}</b> ta xato (<code>{esc(last_err)}</code>)"
            await call.message.answer(
                f"✅ <b>Kanal ulanishi holati:</b>\n\n"
                f"📢 Kanal: <b>{esc(chat.title)}</b> (<code>{esc(channel_id)}</code>)\n"
                f"🤖 Bot maqomi: <b>{esc(member.status)}</b>\n\n"
                f"{'🎉 Bot kanalda Admin — buyurtmalar muammosiz chiqadi!' if is_admin else '⚠️ Botni kanalda Administrator qilib tayinlang!'}"
                f"{repub_line}"
            )
        except Exception as e:
            bot_uname = get_bot_username()
            await call.answer("Kanalda muammo bor!", show_alert=True)
            await call.message.answer(
                f"⚠️ <b>Kanal tekshiruvida xatolik:</b> <code>{esc(e)}</code>\n\n"
                f"Iltimos, @{bot_uname} botini {CHANNEL_LINK} kanaliga <b>Admin</b> sifatida qo'shing va «Xabar joylash» hamda «Xabarlarni tahrirlash» ruxsatlarini yoqing!"
            )

    elif action == "broadcast":
        await call.answer()
        await state.set_state(AdminActionState.broadcast)
        await call.message.answer(
            "📨 Barcha foydalanuvchilarga yuboriladigan xabarni (matn, rasm yoki post) yuboring:",
            reply_markup=cancel_kb(),
        )


async def show_settings_panel(msg: Message):
    """Sozlamalar oynasini chiqarish."""
    text = (
        "⚙️ <b>TIZIM SOZLAMALARI</b>\n\n"
        f"💳 Qabul kartasi: <code>{esc(get_setting('card_number'))}</code>\n"
        f"👤 Karta egasi: <b>{esc(get_setting('card_owner'))}</b>\n"
        f"📊 Komissiya: <b>{get_setting('commission_percent')}%</b>\n"
        f"💵 Min. buyurtma narxi: <b>{fmt_money(get_int_setting('min_order_price'))}</b>\n"
        f"➕ Min. to'ldirish: <b>{fmt_money(get_int_setting('min_topup'))}</b>\n"
        f"📤 Min. pul yechish: <b>{fmt_money(get_int_setting('min_withdraw'))}</b>\n"
        f"❄️ Past baho jazo muddati: <b>{get_setting('freeze_days')} kun</b>\n"
        f"📢 Vakansiya kanali: <code>{esc(get_setting('channel_id'))}</code>\n\n"
        "O'zgartirish uchun kerakli bandni tanlang:"
    )
    kb = ikb(
        [("💳 Karta raqami", "adm:set:card_number"), ("👤 Karta egasi", "adm:set:card_owner")],
        [("📊 Komissiya %", "adm:set:commission_percent"), ("❄️ Jazo kunlari", "adm:set:freeze_days")],
        [("💵 Min. buyurtma", "adm:set:min_order_price"), ("➕ Min. to'ldirish", "adm:set:min_topup")],
        [("📤 Min. yechish", "adm:set:min_withdraw"), ("📢 Kanal manzili", "adm:set:channel_id")],
        [("🔙 Admin panelga qaytish", "adm:home")],
    )
    try:
        await msg.edit_text(text, reply_markup=kb)
    except Exception:
        await msg.answer(text, reply_markup=kb)


# --- Admin FSM kiritish handlerlari ---

@router.message(AdminActionState.search_user, F.text)
async def adm_handle_user_search(message: Message, state: FSMContext):
    """Admin qidirgan foydalanuvchini topib boshqaruv kartasini ochadi."""
    admin = ensure_user(message.from_user)
    if not is_admin_user(admin):
        await state.clear()
        return
    u = find_user_by_query(message.text)
    if not u:
        await message.answer(
            "⚠️ Bunday foydalanuvchi topilmadi (u kamida bir marta botga /start bosgan bo'lishi kerak). "
            "Qayta kiriting yoki ❌ Bekor qilish bosing:"
        )
        return
    await state.clear()
    await message.answer("✅ Foydalanuvchi topildi:", reply_markup=main_menu_kb(admin))
    text, mk = render_admin_user_card(u)
    await message.answer(text, reply_markup=mk)


@router.message(AdminActionState.balance_delta, F.text)
async def adm_handle_balance_delta(message: Message, state: FSMContext, bot: Bot):
    """Admin foydalanuvchi balansiga elektron pul qo'shadi yoki ayiradi."""
    admin = ensure_user(message.from_user)
    if not is_admin_user(admin):
        await state.clear()
        return
    amount = parse_amount(message.text)
    if amount is None:
        await message.answer("⚠️ Musbat butun son kiriting:")
        return

    data = await state.get_data()
    uid = data["target_uid"]
    mode = data["mode"]
    delta = amount if mode == "add" else -amount
    note = f"Admin (@{admin['username'] or admin['tg_id']}) tomonidan o'zgartirildi"

    ok, err = await admin_adjust_balance(uid, delta, note)
    await state.clear()
    if not ok:
        await message.answer(f"⚠️ Xatolik: {err}", reply_markup=main_menu_kb(admin))
        return

    u = user_by_id(uid)
    await message.answer("✅ Elektron balans muvaffaqiyatli yangilandi!", reply_markup=main_menu_kb(admin))
    if u:
        sign_txt = f"+{fmt_money(amount)} qo'shildi" if delta > 0 else f"-{fmt_money(amount)} ayrildi"
        await safe_send(
            bot,
            u["tg_id"],
            f"🏦 <b>Admin tomonidan elektron balansingiz yangilandi:</b> {sign_txt}.\n"
            f"Joriy balansingiz: <b>{fmt_money(u['balance'])}</b>",
        )
        text, mk = render_admin_user_card(u)
        await message.answer(text, reply_markup=mk)


@router.message(AdminActionState.freeze_days, F.text)
async def adm_handle_freeze_days(message: Message, state: FSMContext, bot: Bot):
    """Admin foydalanuvchini kiritilgan kun soniga muzlatadi."""
    admin = ensure_user(message.from_user)
    days = parse_amount(message.text)
    if days is None or days > 365:
        await message.answer("⚠️ 1 dan 365 gacha kun sonini kiriting:")
        return
    data = await state.get_data()
    uid = data["target_uid"]
    until = now_ts() + days * 86400
    db_exec("UPDATE users SET frozen_until=?, freeze_count=freeze_count+1 WHERE id=?", (until, uid))
    await state.clear()

    u = user_by_id(uid)
    await message.answer(f"❄️ Foydalanuvchi {days} kunga muzlatildi!", reply_markup=main_menu_kb(admin))
    if u:
        await safe_send(
            bot,
            u["tg_id"],
            f"❄️ Admin tomonidan hisobingiz <b>{days} kunga</b> ({fmt_time(until)} gacha) muzlatildi.",
        )
        text, mk = render_admin_user_card(u)
        await message.answer(text, reply_markup=mk)


@router.message(AdminActionState.edit_setting, F.text)
async def adm_handle_edit_setting(message: Message, state: FSMContext):
    """Admin tizim sozlamasini yangilaydi."""
    admin = ensure_user(message.from_user)
    data = await state.get_data()
    key = data["setting_key"]
    raw = message.text.strip()

    numeric_keys = {"commission_percent", "min_order_price", "min_topup", "min_withdraw", "freeze_days"}
    if key in numeric_keys:
        val_int = int(raw) if raw.isdigit() else None
        if val_int is None:
            await message.answer("⚠️ Faqat butun son kiriting:")
            return
        if key == "commission_percent" and not (0 <= val_int <= 50):
            await message.answer("⚠️ Komissiya foizi 0 dan 50 gacha bo'lishi kerak:")
            return
        raw = str(val_int)

    set_setting(key, raw)
    await state.clear()
    await message.answer("✅ Sozlama saqlandi!", reply_markup=main_menu_kb(admin))
    await show_settings_panel(message)


@router.message(AdminActionState.add_admin, F.text)
async def adm_handle_add_admin(message: Message, state: FSMContext, bot: Bot):
    """Yangi admin akkaunt qo'shish (@username yoki Telegram ID bo'yicha)."""
    admin = ensure_user(message.from_user)
    q = message.text.strip()
    await state.clear()

    u = find_user_by_query(q)
    if u:
        db_exec("UPDATE users SET is_admin=1 WHERE id=?", (u["id"],))
        await message.answer(
            f"👑 <b>{esc(u['full_name'])}</b> endi tizim admini etib tayinlandi!",
            reply_markup=main_menu_kb(admin),
        )
        await safe_send(bot, u["tg_id"], "👑 Sizga botda <b>Admin</b> huquqi berildi! /start bosing.")
    else:
        uname = q.lstrip("@").lower()
        if not uname:
            await message.answer("⚠️ Noto'g'ri username yoki ID.", reply_markup=main_menu_kb(admin))
            return
        db_exec(
            "INSERT INTO pending_admins (username) VALUES (?) ON CONFLICT (username) DO NOTHING",
            (uname,),
        )
        await message.answer(
            f"✅ <b>@{esc(uname)}</b> adminlar ro'yxatiga qo'shildi!\n"
            f"U botga kirib /start bosishi bilan avtomatik Admin panel ochiladi.",
            reply_markup=main_menu_kb(admin),
        )


@router.message(AdminActionState.broadcast)
async def adm_handle_broadcast(message: Message, state: FSMContext, bot: Bot):
    """Admin yuborgan xabarni barcha bot foydalanuvchilariga tarqatadi."""
    if message.text in ALL_MENU_BUTTONS:
        await state.clear()
        return
    admin = ensure_user(message.from_user)
    await state.clear()

    users = db_all("SELECT tg_id FROM users WHERE is_blocked=0")
    sent_ok = 0
    for u in users:
        try:
            await message.copy_to(u["tg_id"])
            sent_ok += 1
            await asyncio.sleep(0.04)
        except Exception:
            pass

    await message.answer(
        f"📨 E'lon <b>{sent_ok} / {len(users)}</b> ta foydalanuvchiga muvaffaqiyatli yetkazildi!",
        reply_markup=main_menu_kb(admin),
    )
