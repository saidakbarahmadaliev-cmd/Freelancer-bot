"""
Loyihaning barcha asosiy sozlamalari, muhit o'zgaruvchilari (.env / Render ENV) va log tizimi.
"""

import logging
import os
from pathlib import Path

# Loyihaning asosiy ildiz papkasi ('Freelancer loyiha')
BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "freelancer_bot.db"


def _load_local_env(env_path: Path) -> None:
    """Lokal .env faylidan o'zgaruvchilarni yuklaydi (serverdagi OS env ustun turadi)."""
    if not env_path.exists():
        return
    try:
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v
    except Exception:
        pass


_load_local_env(BASE_DIR / ".env")

# Asosiy konfiguratsiya (.env yoki server Environment Variables orqali o'qiladi)
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = "postgresql://" + DATABASE_URL[len("postgres://") :]

DEFAULT_CHANNEL = os.getenv("DEFAULT_CHANNEL", "@freelancer_vakansiya").strip() or "@freelancer_vakansiya"
CHANNEL_LINK = (
    os.getenv("CHANNEL_LINK", "https://t.me/freelancer_vakansiya").strip()
    or "https://t.me/freelancer_vakansiya"
)

# Doimiy Super Admin username'lari (@ belgisiz, kichik harflarda)
SUPER_ADMIN_USERNAMES = {"tradecoder_997"}

# Bir vaqtning o'zida bitta freelancer olishi mumkin bo'lgan maksimal faol buyurtmalar soni
MAX_ACTIVE_ORDERS_PER_FREELANCER = 3
# Topshirilgan ishga mijoz uzoq vaqt javob bermasa avto-qabul qilish vaqti (soatda)
AUTO_COMPLETE_HOURS = 72
# Bir vaqtda ikkita bot nusxasi (polling) to'qnashmasligi uchun lokal port
SINGLE_INSTANCE_PORT = 49731

# Loglarni sozlash (konsolda jarayonlarni kuzatish uchun)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
log = logging.getLogger("freelancer_bot")


class _RuntimeState:
    """Bot ishga tushganda aniqlanadigan dinamik ma'lumotlar (masalan, @username)."""

    bot_username: str = ""


runtime = _RuntimeState()


def get_bot_username() -> str:
    """Botning joriy Telegram username'ini (@ belgisiz) qaytaradi."""
    return runtime.bot_username


def set_bot_username(username: str) -> None:
    """Bot ishga tushganda uning Telegram username'ini saqlaydi."""
    runtime.bot_username = (username or "").strip()
