"""
Orqa fon vazifalari va server xizmatlari:
- 72 soatda topshirilgan buyurtmalarni avto-qabul qilish (auto_complete_delivered_orders)
- Lokal kompyuterda ikkita polling nusxasi to'qnashmasligi uchun yagona nusxa nazorati (ensure_single_instance)
- Render / UptimeRobot 24/7 uyg'oq turishi uchun HTTP health-check serveri (start_health_web_server)
"""

import asyncio
import os
from typing import Optional

from aiohttp import web
from aiogram import Bot, Dispatcher

import database.connection as db_mod
from config.settings import (
    AUTO_COMPLETE_HOURS,
    SINGLE_INSTANCE_PORT,
    get_bot_username,
    log,
)
from database.connection import db_all
from database.queries import complete_order_and_payout, user_by_id
from keyboards.buttons import rating_keyboard
from utils.helpers import fmt_money, now_ts, safe_send


async def auto_complete_delivered_orders(bot: Bot):
    """
    Har 5 daqiqada tekshiradi: agar freelancer ishni yuklagan bo'lsa-yu, mijoz AUTO_COMPLETE_HOURS
    (72 soat) davomida umuman javob bermasa, freelancer haqi kuyib ketmasligi uchun avtomatik qabul qiladi.
    """
    while True:
        try:
            cutoff = now_ts() - AUTO_COMPLETE_HOURS * 3600
            rows = db_all(
                "SELECT * FROM orders WHERE status='delivered' AND delivered_at IS NOT NULL AND delivered_at <= ?",
                (cutoff,),
            )
            for r in rows:
                status_code, payload = await complete_order_and_payout(r["id"], ("delivered",))
                if status_code == "ok" and payload:
                    net, fee, _, pts_delta, _, _ = payload
                    fl = user_by_id(r["freelancer_id"])
                    cl = user_by_id(r["client_id"])
                    if fl:
                        await safe_send(
                            bot,
                            fl["tg_id"],
                            f"✅ Buyurtma #{r['id']} bo'yicha {AUTO_COMPLETE_HOURS} soat ichida javob bo'lmagani sababli avtomatik qabul qilindi.\n"
                            f"💰 Balansingizga <b>{fmt_money(net)}</b> qo'shildi (komissiya: {fmt_money(fee)}).\n"
                            f"🏅 Ishonchlilik darajangizga +{pts_delta} ball qo'shildi!",
                        )
                    if cl:
                        await safe_send(
                            bot,
                            cl["tg_id"],
                            f"ℹ️ Buyurtma #{r['id']} topshirilganiga {AUTO_COMPLETE_HOURS} soat to'lgani sababli avtomatik yakunlandi.",
                            reply_markup=rating_keyboard(r["id"]),
                        )
        except Exception as e:
            log.exception("auto_complete_delivered_orders xatosi: %s", e)
        await asyncio.sleep(300)


async def ensure_single_instance(dp: Dispatcher) -> Optional[asyncio.AbstractServer]:
    """
    Agar botning eski nusxasi fonda ishlab turgan bo'lsa, unga to'xtash signalini yuboradi va portni egallaydi.
    Bu bir vaqtda 2 ta polling nusxasi ishlab qolib, FSM qadamlari uzilib qolishini butunlay yo'qotadi.
    """
    try:
        _, writer = await asyncio.wait_for(
            asyncio.open_connection("127.0.0.1", SINGLE_INSTANCE_PORT),
            timeout=1.0,
        )
        log.warning("Eski bot nusxasi aniqlandi — to'xtatish signali yuborilmoqda...")
        writer.write(b"SHUTDOWN\n")
        await writer.drain()
        writer.close()
        await asyncio.sleep(1.2)
    except Exception:
        pass

    async def _handle_control(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            cmd = (await asyncio.wait_for(reader.readline(), timeout=2.0)).decode(errors="ignore").strip()
            if cmd == "SHUTDOWN":
                log.info("Yangi bot nusxasi ishga tushgani sababli joriy nusxa to'xtatilmoqda...")
                writer.write(b"OK\n")
                await writer.drain()
                asyncio.create_task(dp.stop_polling())
        except Exception:
            pass
        finally:
            writer.close()

    try:
        return await asyncio.start_server(_handle_control, "127.0.0.1", SINGLE_INSTANCE_PORT)
    except Exception as e:
        log.warning("Lokal nazorat portini band qilib bo'lmadi (%s): %s", SINGLE_INSTANCE_PORT, e)
        return None


async def start_health_web_server() -> Optional[web.AppRunner]:
    """
    Render / Koyeb kabi bepul bulut serverlar uchun HTTP health-check portini ochadi.
    UptimeRobot har 5 daqiqada '/' yoki '/health' manziliga so'rov yuborib, botni 24/7 uyg'oq saqlaydi.
    """
    port_raw = os.getenv("PORT", "").strip()
    if not port_raw.isdigit():
        return None

    port = int(port_raw)

    async def _health_handler(_request: web.Request) -> web.Response:
        active_db = db_mod.db_conn
        db_mode = "postgresql" if (active_db and active_db.is_postgres) else "sqlite"
        bot_uname = get_bot_username()
        return web.json_response(
            {
                "ok": True,
                "service": "freelancer-telegram-bot",
                "bot": f"@{bot_uname}" if bot_uname else "starting",
                "database": db_mode,
            }
        )

    app = web.Application()
    app.router.add_get("/", _health_handler)
    app.router.add_get("/health", _health_handler)

    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, host="0.0.0.0", port=port)
    await site.start()
    log.info("24/7 Health-check web server ishga tushdi: 0.0.0.0:%s (/ va /health)", port)
    return runner
