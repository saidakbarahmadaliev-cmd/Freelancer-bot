"""
====================================================================================
TELEGRAM FREELANCER XIZMATI BOTI — ASOSIY ISHGA TUSHIRISH FAYLI (main.py)
====================================================================================
Loyiha modulli papkalarga ajratilgan:
  - config/     : Barcha sozlamalar (.env, token, baza havolasi, kanal va konstantalar)
  - database/   : PostgreSQL / SQLite ikki rejimli baza, sxemalar va pul tranzaksiyalari
  - keyboards/  : Barcha menyu tugmalari, Reply va Inline klaviaturalar
  - states/     : Aiogram FSM jarayon holatlari (bosqichlari)
  - handlers/   : Bot bo'limlari (common, wallet, client, freelancer, chat, rating, admin)
  - services/   : Orqa fon avto-qabul vazifasi va 24/7 server health-check xizmati
  - utils/      : Formatlash, darajalar va yordamchi funksiyalar

Batafsil ma'lumot uchun `help.md` faylini o'qing.
====================================================================================
"""

import asyncio
import os

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

import config.settings as cfg
import database.connection as db_mod
from config.settings import (
    BASE_DIR,
    BOT_TOKEN,
    CHANNEL_LINK,
    DATABASE_URL,
    DB_PATH,
    DEFAULT_CHANNEL,
    SUPER_ADMIN_USERNAMES,
    get_bot_username,
    log,
    set_bot_username,
)
from database import (
    DatabaseAdapter,
    DatabaseFSMStorage,
    SCHEMA_POSTGRES_SQL,
    SCHEMA_SQL,
    SQLiteFSMStorage,
    _translate_pg_sql,
    admin_adjust_balance,
    approve_topup,
    cancel_order_and_refund,
    close_db,
    complete_order_and_payout,
    create_order_with_escrow,
    create_withdraw_request,
    db_all,
    db_exec,
    db_insert_id,
    db_one,
    ensure_user,
    find_user_by_query,
    get_db,
    get_int_setting,
    get_setting,
    init_db,
    lock_escrow_for_order,
    rate_completed_order,
    reject_withdraw_request,
    set_setting,
    user_by_id,
)
from handlers import menu_router, router
from handlers.admin import get_admin_stats_text
from handlers.client import republish_pending_orders
from keyboards import (
    ALL_MENU_BUTTONS,
    BTN_ADMIN_PANEL,
    BTN_CANCEL,
    BTN_FREELANCER,
    BTN_MY_ORDERS,
    BTN_NEW_ORDER,
    BTN_RULES,
    BTN_WALLET,
    ORDER_STATUS_TEXT,
)
from services import (
    auto_complete_delivered_orders,
    ensure_single_instance,
    start_health_web_server,
)
from states import (
    AdminActionState,
    ChatRelayState,
    DeliverWorkState,
    DislikeReviewState,
    FreelancerRegState,
    NewOrderState,
    RevisionRequestState,
    TopUpState,
    WithdrawState,
)
from utils import now_ts


def __getattr__(name: str):
    """Eski skriptlar (masalan, migrate_db.py) uchun dinamik atributlar mosligi."""
    if name == "db_conn":
        return db_mod.db_conn
    if name == "BOT_USERNAME":
        return get_bot_username()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


async def main() -> None:
    """Botni polling rejimida (va bulutda 24/7 health-check port bilan) ishga tushirish."""
    if not BOT_TOKEN:
        raise RuntimeError(
            "BOT_TOKEN topilmadi! Lokal .env fayliga yoki serverning Environment Variables bo'limiga BOT_TOKEN kiriting."
        )

    # 1. Ma'lumotlar bazasini tayyorlash (DATABASE_URL bo'lsa PostgreSQL, bo'lmasa SQLite)
    conn = init_db()

    # 2. Render / Koyeb uchun 24/7 health-check web portni darhol ochish
    health_runner = await start_health_web_server()

    # 3. Bot obyektini yaratish
    bot = Bot(
        token=BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )

    # 4. Dispatcher va baza asosidagi FSM xotirani ulash (menu_router birinchi ulanadi!)
    storage = DatabaseFSMStorage()
    dp = Dispatcher(storage=storage)
    dp.include_router(menu_router)
    dp.include_router(router)

    # 5. Lokal kompyuterda eski ishlab qolgan nusxa bo'lsa to'xtatish (bulut serverda PORT mavjud bo'ladi)
    instance_server = None
    if not os.getenv("PORT"):
        instance_server = await ensure_single_instance(dp)

    # 6. Bot ma'lumotlarini olish va eski webhook bo'lsa tozalash (polling uchun muhim!)
    me = await bot.get_me()
    set_bot_username(me.username or "")
    await bot.delete_webhook(drop_pending_updates=False)

    # 7. Orqa fon vazifasini ishga tushirish
    bg_task = asyncio.create_task(auto_complete_delivered_orders(bot))

    # 8. Kanalga chiqmay qolgan ochiq buyurtmalarni qayta joylash
    try:
        ok_cnt, fail_cnt, last_err = await republish_pending_orders(bot)
        if ok_cnt or fail_cnt:
            log.info("Qayta joylash: %s ta chiqdi, %s ta xato (%s)", ok_cnt, fail_cnt, last_err)
    except Exception as e:
        log.warning("Qayta joylashda xatolik: %s", e)

    db_label = "PostgreSQL (DATABASE_URL)" if conn.is_postgres else f"SQLite ({cfg.DB_PATH})"
    log.info("====================================================")
    log.info("Freelancer Bot ishga tushdi! Username: @%s", get_bot_username())
    log.info("Vakansiyalar kanali: %s", get_setting("channel_id"))
    log.info("Super Admin: @tradecoder_997")
    log.info("Ma'lumotlar bazasi: %s", db_label)
    log.info("====================================================")

    try:
        await dp.start_polling(bot)
    finally:
        bg_task.cancel()
        if health_runner:
            await health_runner.cleanup()
        if instance_server:
            instance_server.close()
            await instance_server.wait_closed()
        await storage.close()
        await bot.session.close()
        close_db()


if __name__ == "__main__":
    asyncio.run(main())
