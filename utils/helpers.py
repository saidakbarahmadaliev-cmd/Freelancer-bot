"""
Yordamchi funksiyalar: pul va vaqt formatlash, HTML xavfsizlik, freelancer darajalari,
komissiya hisoblash va xavfsiz xabar yuborish.
"""

import html
import time
from datetime import datetime
from typing import Any, Optional

from aiogram import Bot

from config.settings import SUPER_ADMIN_USERNAMES, log
from database.connection import db_all, get_int_setting


def now_ts() -> int:
    """Hozirgi vaqtni Unix soniyalarda qaytaradi."""
    return int(time.time())


def fmt_money(amount: int) -> str:
    """Pul miqdorini chiroyli formatda qaytaradi: 150 000 so'm."""
    return f"{amount:,}".replace(",", " ") + " so'm"


def fmt_time(ts: Optional[int]) -> str:
    """Unix vaqtni tushunarli sana-soat formatiga o'tkazadi."""
    if not ts:
        return "—"
    return datetime.fromtimestamp(ts).strftime("%d.%m.%Y %H:%M")


def fmt_remaining(until_ts: int) -> str:
    """Muzlatish tugashigacha qolgan vaqtni hisoblaydi."""
    diff = max(0, until_ts - now_ts())
    days = diff // 86400
    hours = (diff % 86400) // 3600
    mins = (diff % 3600) // 60
    parts = []
    if days:
        parts.append(f"{days} kun")
    if hours:
        parts.append(f"{hours} soat")
    if mins or not parts:
        parts.append(f"{mins} daqiqa")
    return " ".join(parts)


def esc(text: Any) -> str:
    """HTML teglar buzilmasligi uchun matnni xavfsiz kodlaydi."""
    return html.escape(str(text or ""))


def parse_amount(text: Optional[str]) -> Optional[int]:
    """Foydalanuvchi yozgan summani butun songa aylantiradi (masalan: '50 000 so'm' -> 50000)."""
    if not text:
        return None
    cleaned = text.lower()
    for token in ("so'm", "so‘m", "so`m", "som", "sum", "uzs", "сўм", "сум", " ", ",", ".", "_"):
        cleaned = cleaned.replace(token, "")
    cleaned = cleaned.strip()
    return int(cleaned) if cleaned.isdigit() and int(cleaned) > 0 else None


def calc_commission(price: int) -> tuple[int, int]:
    """Buyurtma narxidan platforma komissiyasi va freelancerga tegadigan sof summani hisoblaydi."""
    pct = get_int_setting("commission_percent")
    fee = (price * pct) // 100
    net = price - fee
    return fee, net


def is_user_frozen(user: Any) -> bool:
    """Freelancer hisobi hozirda muzlatilgan yoki yo'qligini tekshiradi."""
    return user["frozen_until"] > now_ts()


def avg_rating_str(user: Any) -> str:
    """Freelancerning o'rtacha reytingini hisoblab matn qaytaradi."""
    if user["rating_count"] == 0:
        return "Yangi (baholanmagan)"
    avg = user["rating_sum"] / user["rating_count"]
    return f"{avg:.1f} / 5.0 ({user['rating_count']} ta baho)"


# Freelancerlar ishonchlilik darajalari jadvali: (kerakli_ball, daraja_raqami, unvon_nomi, izoh)
FREELANCER_LEVELS = [
    (0, 1, "🌱 Boshlang'ich", "Yangi ijrochi"),
    (30, 2, "🥉 Tajribali", "Sinovdan o'tgan freelancer"),
    (80, 3, "🥈 Ishonchli Usta ✅", "Ishonchliligi tasdiqlangan"),
    (180, 4, "🥇 Ekspert 🛡", "Yuqori ishonchli mutaxassis"),
    (350, 5, "💎 Elita / Pro 👑", "Eng ishonchli Top Freelancer"),
]


def get_freelancer_level(points: int) -> tuple[int, str, str, Optional[int]]:
    """
    Ishonchlilik ballariga qarab freelancer darajasini aniqlaydi.
    Qaytaradi: (daraja_raqami, unvon_nomi, tavsif, keyingi_daraja_bali).
    """
    pts = max(0, int(points or 0))
    current = FREELANCER_LEVELS[0]
    next_pts: Optional[int] = None
    for i, item in enumerate(FREELANCER_LEVELS):
        if pts >= item[0]:
            current = item
            next_pts = FREELANCER_LEVELS[i + 1][0] if i + 1 < len(FREELANCER_LEVELS) else None
        else:
            break
    return current[1], current[2], current[3], next_pts


def format_level_badge(user: Any) -> str:
    """Freelancer darajasini qisqa va chiroyli ko'rinishda qaytaradi."""
    pts = user["trust_points"] if "trust_points" in user.keys() else 0
    lvl, title, _, _ = get_freelancer_level(pts)
    return f"{title} ({lvl}-daraja, {pts} ball)"


def format_level_progress(points: int) -> str:
    """Freelancer kabineti uchun keyingi darajagacha progress chizig'ini yasaydi."""
    pts = max(0, int(points or 0))
    lvl, _, _, next_pts = get_freelancer_level(pts)
    if next_pts is None:
        return f"▰▰▰▰▰▰▰▰ MAX ({pts} ball — Maksimal daraja!)"
    prev_pts = FREELANCER_LEVELS[lvl - 1][0]
    span = max(1, next_pts - prev_pts)
    filled = min(8, max(0, round(((pts - prev_pts) / span) * 8)))
    bar = "▰" * filled + "▱" * (8 - filled)
    left = max(0, next_pts - pts)
    return f"{bar} ({pts} / {next_pts} ball — keyingi darajagacha {left} ball)"


def is_admin_user(user: Any) -> bool:
    """Foydalanuvchi admin ekanligini tekshiradi."""
    if (user["username"] or "").lower() in SUPER_ADMIN_USERNAMES:
        return True
    return bool(user["is_admin"])


def check_blocked(user: Any) -> Optional[str]:
    """Agar foydalanuvchi admin tomonidan bloklangan bo'lsa ogohlantirish matnini qaytaradi."""
    if user["is_blocked"] and not is_admin_user(user):
        return (
            "🚫 <b>Sizning hisobingiz admin tomonidan bloklangan.</b>\n"
            "Murojaat uchun admin: @tradecoder_997"
        )
    return None


async def safe_send(bot: Bot, tg_id: int, text: str, **kwargs) -> bool:
    """Xabar yuborishda xatolik (bloklangan bot va h.k.) bo'lsa bot to'xtab qolmasligini ta'minlaydi."""
    try:
        await bot.send_message(tg_id, text, **kwargs)
        return True
    except Exception as e:
        log.warning("Xabar yuborilmadi (tg_id=%s): %s", tg_id, e)
        return False


async def notify_all_admins(bot: Bot, text: str, **kwargs) -> None:
    """Tizimdagi barcha adminlarga bildirishnoma yuboradi."""
    admins = db_all("SELECT tg_id FROM users WHERE is_admin=1")
    for adm in admins:
        await safe_send(bot, adm["tg_id"], text, **kwargs)
