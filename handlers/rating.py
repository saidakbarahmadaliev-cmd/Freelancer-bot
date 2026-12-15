"""
Baholash va Jazo bo'limi: Mijoz 1..5 yulduz baho berganda ishonchlilik darajasi ballarini
qo'shish yoki past baho (1-2 yulduz) uchun freelancer hisobini 3 kunga muzlatish jazosi.
"""

from aiogram import Bot, F
from aiogram.types import CallbackQuery

from database.connection import db_one, get_int_setting
from database.queries import (
    complete_order_and_payout,
    ensure_user,
    rate_completed_order,
    user_by_id,
)
from handlers.routers import router
from keyboards.buttons import ikb
from utils.helpers import (
    esc,
    fmt_money,
    fmt_time,
    format_level_badge,
    notify_all_admins,
    safe_send,
)


async def notify_penalty_applied(bot: Bot, order_id: int, freelancer_id: int, stars: int):
    """Freelancerga va adminlarga 3 kunlik muzlatish jazosi qo'llangani haqida xabar yuboradi."""
    fl = user_by_id(freelancer_id)
    if not fl:
        return
    freeze_days = get_int_setting("freeze_days")
    until_str = fmt_time(fl["frozen_until"])

    await safe_send(
        bot,
        fl["tg_id"],
        f"❄️ <b>DIQQAT! HISOBINGIZ {freeze_days} KUNGA MUZLATILDI!</b>\n\n"
        f"Buyurtma #{order_id} bo'yicha mijoz sizning ishingizga <b>{'⭐' * stars} ({stars}/5 — juda past baho)</b> qo'ydi.\n\n"
        f"⚖️ <b>Platforma qonuniga asosan:</b>\n"
        f"• Hisobingiz <b>{until_str}</b> gacha ({freeze_days} kun muddatga) muzlatildi.\n"
        f"• Shu {freeze_days} kun davomida yangi buyurtma ololmaysiz va balansingizdan pul yecha olmaysiz.\n"
        f"• Muzlatish muddati tugagach cheklov avtomatik yechiladi.",
    )
    await notify_all_admins(
        bot,
        f"⚖️ <b>JAZO QO'LLANDI (3 KUN MUZLATISH)</b>\n\n"
        f"📋 Buyurtma: #{order_id}\n"
        f"👨‍💻 Freelancer: <b>{esc(fl['full_name'])}</b> "
        f"({('@' + esc(fl['username'])) if fl['username'] else 'id:' + str(fl['tg_id'])})\n"
        f"⭐ Qo'yilgan baho: {stars}/5\n"
        f"❄️ Muzlatildi: <b>{until_str}</b> gacha",
    )


@router.callback_query(F.data.startswith("dislike_confirm:"))
async def cb_dislike_and_penalize(call: CallbackQuery, bot: Bot):
    """
    Mijoz 'Ish yoqmadi' tugmasini bosib 1 yoki 2 yulduzni tasdiqlaganda:
    - Mijozga pul qaytarilmaydi;
    - Pul freelancer hisobiga o'tadi, lekin freelancer hisobi darhol 3 kunga muzlatiladi!
    """
    _, order_id_s, stars_s = call.data.split(":")
    order_id, stars = int(order_id_s), int(stars_s)
    user = ensure_user(call.from_user)
    order = db_one("SELECT * FROM orders WHERE id=?", (order_id,))

    if not order or order["client_id"] != user["id"] or order["status"] != "delivered":
        await call.answer("Bu buyurtma allaqachon yakunlangan!", show_alert=True)
        return

    status_code, payload = await complete_order_and_payout(
        order_id,
        allowed_statuses=("delivered",),
        rating=stars,
        review_text="Mijoz ishdan norozi bo'ldi (past baho)",
    )
    if status_code == "no_balance":
        await call.answer("Avval hamyonni to'ldiring!", show_alert=True)
        await call.message.answer(
            f"⚠️ <b>Buyurtmani yakunlash uchun elektron balansingizda {fmt_money(order['price'])} bo'lishi shart!</b>\n"
            f"Qoidaga ko'ra mijozga pul qaytarilmaydi — avval balansni to'ldirib keyin yakunlang:",
            reply_markup=ikb([("➕ Balansni to'ldirish", "wal:topup")]),
        )
        return
    if status_code != "ok" or payload is None:
        await call.answer("Amalni bajarib bo'lmadi!", show_alert=True)
        return

    net, fee, was_frozen, _, _, _ = payload
    freeze_days = get_int_setting("freeze_days")
    await call.answer("Past baho qo'yildi va freelancer muzlatildi! ❄️")

    await call.message.edit_text(
        f"⚖️ <b>Buyurtma #{order_id} yakunlandi (Baho: {'⭐' * stars}).</b>\n\n"
        f"Platforma qonuniga muvofiq freelancer hisobi <b>{freeze_days} kunga muzlatildi</b> "
        f"va u {freeze_days} kun mobaynida ishlay olmaydi. Mijozga pullar qaytarilmaydi."
    )

    fl = user_by_id(order["freelancer_id"])
    if fl:
        await safe_send(
            bot,
            fl["tg_id"],
            f"💰 Buyurtma #{order_id} yakunlandi: balansingizga <b>{fmt_money(net)}</b> tushdi (komissiya: {fmt_money(fee)}).",
        )
    if was_frozen:
        await notify_penalty_applied(bot, order_id, order["freelancer_id"], stars)


@router.callback_query(F.data.startswith("rate:"))
async def cb_rate_freelancer(call: CallbackQuery, bot: Bot):
    """Mijoz 'Qabul qilish' tugmasini bosgandan so'ng 1..5 yulduz baho berganda ishlaydi."""
    _, order_id_s, stars_s = call.data.split(":")
    order_id, stars = int(order_id_s), int(stars_s)
    user = ensure_user(call.from_user)
    order = db_one("SELECT * FROM orders WHERE id=?", (order_id,))

    if not order or order["client_id"] != user["id"]:
        await call.answer("Ruxsat yo'q!", show_alert=True)
        return

    rate_res = await rate_completed_order(order_id, stars)
    if rate_res is None:
        await call.answer("Bu buyurtmaga allaqachon baho berilgan!", show_alert=True)
        return

    was_frozen, pts_delta, old_lvl, new_lvl = rate_res
    await call.answer("Bahoyingiz qabul qilindi! 🙏")
    freeze_days = get_int_setting("freeze_days")

    if was_frozen:
        await call.message.edit_text(
            f"⚖️ Siz <b>{'⭐' * stars} ({stars}/5)</b> past baho qo'ydingiz.\n"
            f"Qoidaga asosan freelancer hisobi <b>{freeze_days} kunga muzlatildi</b> va ishonchlilik bali kamaytirildi!"
        )
        await notify_penalty_applied(bot, order_id, order["freelancer_id"], stars)
    else:
        fl = user_by_id(order["freelancer_id"])
        badge_txt = format_level_badge(fl) if fl else ""
        await call.message.edit_text(
            f"🌟 Siz freelancerga <b>{'⭐' * stars} ({stars}/5)</b> baho berdingiz!\n"
            f"Freelancer ishonchlilik darajasi: <b>{badge_txt}</b>. Xizmatingiz uchun rahmat!"
        )
        if fl:
            bonus_txt = f" (+{pts_delta} ishonchlilik bali qo'shildi!)" if pts_delta > 0 else ""
            lvl_up = (
                f"\n\n🎊 <b>TABRIKLAYMIZ!</b> Siz yangi ishonchlilik darajasiga ko'tarildingiz: <b>{badge_txt}</b>!"
                if new_lvl > old_lvl
                else f"\n🏅 Joriy darajangiz: <b>{badge_txt}</b>"
            )
            await safe_send(
                bot,
                fl["tg_id"],
                f"🌟 Buyurtma #{order_id} bo'yicha mijoz sizga <b>{'⭐' * stars} ({stars}/5)</b> baho qo'ydi!{bonus_txt}{lvl_up}",
            )
