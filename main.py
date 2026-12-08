"""
====================================================================================
TELEGRAM FREELANCER XIZMATI BOTI (Python + Aiogram 3.x + SQLite + Polling)
====================================================================================
Loyiha tavsifi:
  - Mijoz bot orqali buyurtma yaratadi (balansda pul bo'lmasa ham e'lon joylay oladi;
    agar balansi yetarli bo'lsa darhol escrow'da band qilinadi, aks holda ish yakunida to'laydi).
  - Buyurtma avtomatik ravishda @freelancer_vakansiya kanaliga chiqadi.
  - Kanaldan birinchi bo'lib tugmani bosgan freelancer buyurtmani oladi va ishni boshlaydi.
  - Mijoz va freelancer faqat bot orqali (anonim tarzda) muloqot qiladi va fayl almashadi.
  - Freelancer ishni yaxshi topshirganida unga ishonchlilik ballari va Daraja (1..5 daraja)
    qo'shib boriladi (ishonchliligini tasdiqlovchi unvon).
  - Freelancer ishni yuklagach, mijoz qabul qilsa — pul freelancerning yechib olinadigan
    elektron hisobiga (komissiya ushlangan holda) o'tadi.
  - Jazo qonuni: Agar freelancer ishi mijozga yoqmasa va mijoz past baho (1-2 yulduz) qo'ysa,
    mijozga pul qaytarilmaydi, pul freelancer balansiga tushadi, lekin freelancer hisobi
    3 kunga muzlatiladi (3 kun davomida yangi ish ololmaydi va pul yecha olmaydi).
  - Barcha pul operatsiyalari, sozlamalar, foydalanuvchilar va buyurtmalar Admin panel
    orqali boshqariladi. Standart Super Admin: @tradecoder_997.
====================================================================================
"""

# ==.::Kutubxonalar va Sozlamalar:.==

import asyncio
import html
import json
import logging
import os
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Optional

from aiohttp import web
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.base import BaseStorage, StateType, StorageKey
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:  # pragma: no cover
    psycopg = None
    dict_row = None

# Barcha fayllar shu papkada joylashadi ('Freelancer loyiha')
BASE_DIR = Path(__file__).resolve().parent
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
CHANNEL_LINK = os.getenv("CHANNEL_LINK", "https://t.me/freelancer_vakansiya").strip() or "https://t.me/freelancer_vakansiya"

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

# Bot username ishga tushganda avtomatik aniqlanadi
BOT_USERNAME = ""


# ==.::Ma'lumotlar Bazasi (PostgreSQL + SQLite Ikki Rejimli Adapter):.==

DB_INTEGRITY_ERRORS: tuple[type[BaseException], ...] = (
    (sqlite3.IntegrityError, psycopg.IntegrityError)
    if psycopg is not None
    else (sqlite3.IntegrityError,)
)


def _translate_pg_sql(sql: str) -> str:
    """SQLite uslubidagi '?' parametrlarni PostgreSQL '%s' formatiga xavfsiz o'giradi."""
    stripped = sql.strip()
    if stripped.upper() == "BEGIN IMMEDIATE":
        return "BEGIN"
    out: list[str] = []
    in_quote = False
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch == "'":
            out.append(ch)
            if in_quote and i + 1 < n and sql[i + 1] == "'":
                out.append("'")
                i += 2
                continue
            in_quote = not in_quote
        elif ch == "?" and not in_quote:
            out.append("%s")
        elif ch == "%" and not in_quote:
            out.append("%%")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


class DatabaseAdapter:
    """
    DATABASE_URL berilgan bo'lsa PostgreSQL (Neon / Supabase / Render) bilan,
    aks holda lokal SQLite (freelancer_bot.db) bilan bir xil interfeysda ishlaydi.
    Serverless PostgreSQL uzilishlarida avtomatik qayta ulanadi.
    """

    def __init__(self, database_url: str = "", sqlite_path: Path = DB_PATH):
        self.database_url = database_url.strip()
        self.sqlite_path = sqlite_path
        self.is_postgres = bool(self.database_url)
        self._conn: Any = None
        self._in_tx: bool = False
        self._connect()

    def _connect(self) -> None:
        if self.is_postgres:
            if psycopg is None:
                raise RuntimeError("PostgreSQL uchun 'psycopg[binary]' o'rnatilgan bo'lishi shart!")
            self._conn = psycopg.connect(
                self.database_url,
                autocommit=True,
                row_factory=dict_row,
                connect_timeout=15,
            )
        else:
            self._conn = sqlite3.connect(self.sqlite_path, check_same_thread=False, timeout=15.0)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
        self._in_tx = False

    def _is_pg_conn_error(self, exc: BaseException) -> bool:
        if not self.is_postgres or psycopg is None:
            return False
        return isinstance(exc, (psycopg.OperationalError, psycopg.InterfaceError))

    def execute(self, sql: str, args: tuple = ()) -> Any:
        if not self.is_postgres:
            return self._conn.execute(sql, args)

        pg_sql = _translate_pg_sql(sql)
        is_begin = pg_sql.strip().upper() == "BEGIN"

        if is_begin:
            if getattr(self._conn, "closed", False):
                self._connect()
            try:
                cur = self._conn.execute("BEGIN")
            except Exception as e:
                if not self._is_pg_conn_error(e):
                    raise
                log.warning("PostgreSQL ulanishi yangilanmoqda (BEGIN)...")
                self._connect()
                cur = self._conn.execute("BEGIN")
            self._in_tx = True
            return cur

        if getattr(self._conn, "closed", False) and not self._in_tx:
            self._connect()

        try:
            return self._conn.execute(pg_sql, args)
        except Exception as e:
            if not self._in_tx and self._is_pg_conn_error(e):
                log.warning("PostgreSQL ulanishi uzilgan edi — qayta ulanib so'rov takrorlanmoqda...")
                self._connect()
                return self._conn.execute(pg_sql, args)
            raise

    def insert_id(self, sql: str, args: tuple = (), commit: bool = True) -> int:
        """Yangi qator qo'shib, uning yaratilgan ID raqamini qaytaradi (SQLite + PostgreSQL)."""
        if self.is_postgres:
            pg_sql = f"{sql.rstrip().rstrip(';')} RETURNING id"
            cur = self.execute(pg_sql, args)
            row = cur.fetchone()
            if commit and self._in_tx:
                self.commit()
            return int(row["id"])
        cur = self._conn.execute(sql, args)
        new_id = int(cur.lastrowid)
        if commit:
            self._conn.commit()
        return new_id

    def executescript(self, script: str) -> None:
        if self.is_postgres:
            for stmt in script.split(";"):
                s = stmt.strip()
                if s:
                    self.execute(s)
        else:
            self._conn.executescript(script)

    def commit(self) -> None:
        if self.is_postgres:
            if self._in_tx:
                self._conn.execute("COMMIT")
                self._in_tx = False
        else:
            self._conn.commit()

    def rollback(self) -> None:
        if self.is_postgres:
            try:
                if not getattr(self._conn, "closed", True):
                    self._conn.execute("ROLLBACK")
            except Exception:
                pass
            self._in_tx = False
        else:
            self._conn.rollback()

    def close(self) -> None:
        try:
            if self._conn is not None:
                self._conn.close()
        except Exception:
            pass


# Ma'lumotlar bazasi ulanishi va pul operatsiyalari xavfsizligi uchun asinxron qulf (Lock)
db_conn: Optional[DatabaseAdapter] = None
money_lock = asyncio.Lock()

SCHEMA_SQL = """
-- Tizim sozlamalari jadvali (Admin panel orqali istalgan vaqt o'zgartiriladi)
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Foydalanuvchilar jadvali (mijozlar, freelancerlar va adminlar)
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tg_id INTEGER UNIQUE NOT NULL,
    full_name TEXT NOT NULL DEFAULT '',
    username TEXT NOT NULL DEFAULT '',
    balance INTEGER NOT NULL DEFAULT 0 CHECK (balance >= 0),
    is_freelancer INTEGER NOT NULL DEFAULT 0,
    skills TEXT NOT NULL DEFAULT '',
    bio TEXT NOT NULL DEFAULT '',
    is_admin INTEGER NOT NULL DEFAULT 0,
    is_blocked INTEGER NOT NULL DEFAULT 0,
    frozen_until INTEGER NOT NULL DEFAULT 0,
    freeze_count INTEGER NOT NULL DEFAULT 0,
    rating_sum INTEGER NOT NULL DEFAULT 0,
    rating_count INTEGER NOT NULL DEFAULT 0,
    completed_orders INTEGER NOT NULL DEFAULT 0,
    trust_points INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL
);

-- Hali botga kirmagan, lekin username orqali tayinlangan adminlar ro'yxati
CREATE TABLE IF NOT EXISTS pending_admins (
    username TEXT PRIMARY KEY
);

-- Buyurtmalar jadvali
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id INTEGER NOT NULL,
    freelancer_id INTEGER,
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    attachment_file_id TEXT NOT NULL DEFAULT '',
    attachment_type TEXT NOT NULL DEFAULT '',
    deadline TEXT NOT NULL,
    price INTEGER NOT NULL CHECK (price > 0),
    escrow_paid INTEGER NOT NULL DEFAULT 0,
    -- Holatlar: open | in_progress | delivered | completed | cancelled
    status TEXT NOT NULL DEFAULT 'open',
    channel_msg_id INTEGER,
    rating INTEGER,
    review_text TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL,
    taken_at INTEGER,
    delivered_at INTEGER,
    completed_at INTEGER
);

-- Freelancer tomonidan yuklangan tayyor ishlar tarixi
CREATE TABLE IF NOT EXISTS deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL,
    chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    created_at INTEGER NOT NULL
);

-- Mijoz va freelancer o'rtasidagi anonim bot yozishmalari tarixi
CREATE TABLE IF NOT EXISTS order_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL,
    sender_id INTEGER NOT NULL,
    sender_role TEXT NOT NULL,
    chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    created_at INTEGER NOT NULL
);

-- Elektron balansni to'ldirish so'rovlari (chek bilan)
CREATE TABLE IF NOT EXISTS topups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    amount INTEGER NOT NULL CHECK (amount > 0),
    receipt_file_id TEXT NOT NULL,
    receipt_type TEXT NOT NULL DEFAULT 'photo',
    -- Holatlar: pending | approved | rejected
    status TEXT NOT NULL DEFAULT 'pending',
    processed_by INTEGER,
    created_at INTEGER NOT NULL,
    processed_at INTEGER
);

-- Elektron balansdan kartaga pul yechish so'rovlari
CREATE TABLE IF NOT EXISTS withdrawals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    amount INTEGER NOT NULL CHECK (amount > 0),
    card_info TEXT NOT NULL,
    -- Holatlar: pending | paid | rejected
    status TEXT NOT NULL DEFAULT 'pending',
    processed_by INTEGER,
    created_at INTEGER NOT NULL,
    processed_at INTEGER
);

-- Barcha elektron pul o'tkazmalari jurnali (audit uchun)
CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    amount INTEGER NOT NULL,
    tx_type TEXT NOT NULL,
    order_id INTEGER,
    note TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL
);

-- FSM holatlari jadvali (qadamlar bot qayta ishga tushganda ham uzilib qolmasligi uchun)
CREATE TABLE IF NOT EXISTS fsm_states (
    storage_key TEXT PRIMARY KEY,
    state TEXT,
    data TEXT NOT NULL DEFAULT '{}',
    updated_at INTEGER NOT NULL
);
"""

SCHEMA_POSTGRES_SQL = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id SERIAL PRIMARY KEY,
    tg_id BIGINT UNIQUE NOT NULL,
    full_name TEXT NOT NULL DEFAULT '',
    username TEXT NOT NULL DEFAULT '',
    balance BIGINT NOT NULL DEFAULT 0 CHECK (balance >= 0),
    is_freelancer INTEGER NOT NULL DEFAULT 0,
    skills TEXT NOT NULL DEFAULT '',
    bio TEXT NOT NULL DEFAULT '',
    is_admin INTEGER NOT NULL DEFAULT 0,
    is_blocked INTEGER NOT NULL DEFAULT 0,
    frozen_until BIGINT NOT NULL DEFAULT 0,
    freeze_count INTEGER NOT NULL DEFAULT 0,
    rating_sum INTEGER NOT NULL DEFAULT 0,
    rating_count INTEGER NOT NULL DEFAULT 0,
    completed_orders INTEGER NOT NULL DEFAULT 0,
    trust_points INTEGER NOT NULL DEFAULT 0,
    created_at BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS pending_admins (
    username TEXT PRIMARY KEY
);

CREATE TABLE IF NOT EXISTS orders (
    id SERIAL PRIMARY KEY,
    client_id INTEGER NOT NULL,
    freelancer_id INTEGER,
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    attachment_file_id TEXT NOT NULL DEFAULT '',
    attachment_type TEXT NOT NULL DEFAULT '',
    deadline TEXT NOT NULL,
    price BIGINT NOT NULL CHECK (price > 0),
    escrow_paid INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'open',
    channel_msg_id BIGINT,
    rating INTEGER,
    review_text TEXT NOT NULL DEFAULT '',
    created_at BIGINT NOT NULL,
    taken_at BIGINT,
    delivered_at BIGINT,
    completed_at BIGINT
);

CREATE TABLE IF NOT EXISTS deliveries (
    id SERIAL PRIMARY KEY,
    order_id INTEGER NOT NULL,
    chat_id BIGINT NOT NULL,
    message_id BIGINT NOT NULL,
    created_at BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS order_messages (
    id SERIAL PRIMARY KEY,
    order_id INTEGER NOT NULL,
    sender_id INTEGER NOT NULL,
    sender_role TEXT NOT NULL,
    chat_id BIGINT NOT NULL,
    message_id BIGINT NOT NULL,
    created_at BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS topups (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL,
    amount BIGINT NOT NULL CHECK (amount > 0),
    receipt_file_id TEXT NOT NULL,
    receipt_type TEXT NOT NULL DEFAULT 'photo',
    status TEXT NOT NULL DEFAULT 'pending',
    processed_by INTEGER,
    created_at BIGINT NOT NULL,
    processed_at BIGINT
);

CREATE TABLE IF NOT EXISTS withdrawals (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL,
    amount BIGINT NOT NULL CHECK (amount > 0),
    card_info TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    processed_by INTEGER,
    created_at BIGINT NOT NULL,
    processed_at BIGINT
);

CREATE TABLE IF NOT EXISTS transactions (
    id SERIAL PRIMARY KEY,
    user_id INTEGER,
    amount BIGINT NOT NULL,
    tx_type TEXT NOT NULL,
    order_id INTEGER,
    note TEXT NOT NULL DEFAULT '',
    created_at BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS fsm_states (
    storage_key TEXT PRIMARY KEY,
    state TEXT,
    data TEXT NOT NULL DEFAULT '{}',
    updated_at BIGINT NOT NULL
);
"""

# Boshlang'ich standart sozlamalar
DEFAULT_SETTINGS = {
    "card_number": "8600 0000 0000 0000",
    "card_owner": "Admin paneldan karta egasini kiriting",
    "commission_percent": "10",
    "min_order_price": "10000",
    "max_order_price": "50000000",
    "min_topup": "10000",
    "min_withdraw": "20000",
    "freeze_days": "3",
    "low_rating_max": "2",
    "channel_id": DEFAULT_CHANNEL,
}


def init_db() -> None:
    """Ma'lumotlar bazasini (PostgreSQL yoki SQLite) ishga tushiradi va standart sozlamalarni yozadi."""
    global db_conn
    db_conn = DatabaseAdapter(database_url=DATABASE_URL, sqlite_path=DB_PATH)

    if db_conn.is_postgres:
        db_conn.executescript(SCHEMA_POSTGRES_SQL)
        # PostgreSQL SERIAL ketma-ketliklarini mavjud maksimal ID larga moslab qo'yish
        for tbl in ("users", "orders", "deliveries", "order_messages", "topups", "withdrawals", "transactions"):
            db_conn.execute(
                f"SELECT setval(pg_get_serial_sequence('{tbl}', 'id'), "
                f"COALESCE((SELECT MAX(id) FROM {tbl}), 1), (SELECT COUNT(*) > 0 FROM {tbl}))"
            )
    else:
        db_conn.executescript(SCHEMA_SQL)
        # Eski SQLite bazaga yangi ustunlarni xavfsiz qo'shish (migratsiya)
        user_cols = {r["name"] for r in db_conn.execute("PRAGMA table_info(users)").fetchall()}
        if "trust_points" not in user_cols:
            db_conn.execute("ALTER TABLE users ADD COLUMN trust_points INTEGER NOT NULL DEFAULT 0")

        order_cols = {r["name"] for r in db_conn.execute("PRAGMA table_info(orders)").fetchall()}
        if "escrow_paid" not in order_cols:
            db_conn.execute("ALTER TABLE orders ADD COLUMN escrow_paid INTEGER NOT NULL DEFAULT 1")
        if "attachment_file_id" not in order_cols:
            db_conn.execute("ALTER TABLE orders ADD COLUMN attachment_file_id TEXT NOT NULL DEFAULT ''")
        if "attachment_type" not in order_cols:
            db_conn.execute("ALTER TABLE orders ADD COLUMN attachment_type TEXT NOT NULL DEFAULT ''")

    # Standart sozlamalarni kiritish (agar oldin kiritilmagan bo'lsa)
    for k, v in DEFAULT_SETTINGS.items():
        db_conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT (key) DO NOTHING",
            (k, v),
        )
    # Super admin username'larini kutayotgan adminlarga ham qo'shib qo'yamiz
    for uname in SUPER_ADMIN_USERNAMES:
        db_conn.execute(
            "INSERT INTO pending_admins (username) VALUES (?) ON CONFLICT (username) DO NOTHING",
            (uname.lower(),),
        )
    db_conn.commit()


def db_one(sql: str, args: tuple = ()) -> Optional[sqlite3.Row]:
    """Bazadan bitta qatorni o'qib olish."""
    cur = db_conn.execute(sql, args)
    return cur.fetchone()


def db_all(sql: str, args: tuple = ()) -> list[sqlite3.Row]:
    """Bazadan bir nechta qatorlarni o'qib olish."""
    cur = db_conn.execute(sql, args)
    return cur.fetchall()


def db_exec(sql: str, args: tuple = ()) -> sqlite3.Cursor:
    """Bazaga o'zgartirish kiritish va saqlash (commit)."""
    cur = db_conn.execute(sql, args)
    db_conn.commit()
    return cur


def get_setting(key: str) -> str:
    """Sozlama qiymatini matn ko'rinishida olish."""
    row = db_one("SELECT value FROM settings WHERE key=?", (key,))
    return row["value"] if row else DEFAULT_SETTINGS.get(key, "")


def get_int_setting(key: str) -> int:
    """Sozlama qiymatini butun son ko'rinishida olish."""
    val = get_setting(key)
    return int(val) if val.lstrip("-").isdigit() else int(DEFAULT_SETTINGS.get(key, "0"))


def set_setting(key: str, value: str) -> None:
    """Sozlama qiymatini yangilash."""
    db_exec(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, str(value).strip()),
    )


# ==.::Yordamchi Funksiyalar va Elektron Pul Tizimi:.==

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


def esc(text) -> str:
    """HTML teglar buzilmasligi uchun matnni xavfsiz kodlaydi."""
    return html.escape(str(text or ""))


class DatabaseFSMStorage(BaseStorage):
    """FSM holatlarini asosiy ma'lumotlar bazasida (PostgreSQL yoki SQLite) doimiy saqlaydi."""

    def __init__(self, db_path: Optional[Path] = None):
        self._db_path = db_path

    @staticmethod
    def _key_str(key: StorageKey) -> str:
        return f"{key.bot_id}:{key.chat_id}:{key.user_id}:{key.thread_id or 0}:{key.destiny}"

    async def set_state(self, key: StorageKey, state: StateType = None) -> None:
        k = self._key_str(key)
        state_str = state.state if isinstance(state, State) else state
        db_exec(
            "INSERT INTO fsm_states (storage_key, state, data, updated_at) VALUES (?, ?, '{}', ?) "
            "ON CONFLICT(storage_key) DO UPDATE SET state=excluded.state, updated_at=excluded.updated_at",
            (k, state_str, now_ts()),
        )

    async def get_state(self, key: StorageKey) -> Optional[str]:
        row = db_one("SELECT state FROM fsm_states WHERE storage_key=?", (self._key_str(key),))
        return row["state"] if row else None

    async def set_data(self, key: StorageKey, data: Mapping[str, Any]) -> None:
        k = self._key_str(key)
        dumped = json.dumps(dict(data), ensure_ascii=False)
        db_exec(
            "INSERT INTO fsm_states (storage_key, state, data, updated_at) VALUES (?, NULL, ?, ?) "
            "ON CONFLICT(storage_key) DO UPDATE SET data=excluded.data, updated_at=excluded.updated_at",
            (k, dumped, now_ts()),
        )

    async def get_data(self, key: StorageKey) -> dict[str, Any]:
        row = db_one("SELECT data FROM fsm_states WHERE storage_key=?", (self._key_str(key),))
        if not row or not row["data"]:
            return {}
        try:
            parsed = json.loads(row["data"])
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}

    async def close(self) -> None:
        pass


SQLiteFSMStorage = DatabaseFSMStorage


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


def is_user_frozen(user: sqlite3.Row) -> bool:
    """Freelancer hisobi hozirda muzlatilgan yoki yo'qligini tekshiradi."""
    return user["frozen_until"] > now_ts()


def avg_rating_str(user: sqlite3.Row) -> str:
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


def format_level_badge(user: sqlite3.Row) -> str:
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


def ensure_user(tg_user) -> sqlite3.Row:
    """
    Telegram foydalanuvchisini bazadan topadi yoki yangi yaratadi.
    Agar username @tradecoder_997 (yoki pending_admins ichida) bo'lsa, avtomatik admin beradi.
    """
    uname = (tg_user.username or "").strip()
    uname_low = uname.lower()
    full_name = (tg_user.full_name or "Foydalanuvchi").strip()

    should_be_admin = 1 if uname_low in SUPER_ADMIN_USERNAMES else 0
    if uname_low and not should_be_admin:
        p = db_one("SELECT 1 FROM pending_admins WHERE username=?", (uname_low,))
        if p:
            should_be_admin = 1

    row = db_one("SELECT * FROM users WHERE tg_id=?", (tg_user.id,))
    if row is None:
        db_exec(
            "INSERT INTO users (tg_id, full_name, username, is_admin, created_at) VALUES (?, ?, ?, ?, ?)",
            (tg_user.id, full_name, uname, should_be_admin, now_ts()),
        )
    else:
        new_admin = 1 if (row["is_admin"] or should_be_admin) else 0
        if row["full_name"] != full_name or row["username"] != uname or row["is_admin"] != new_admin:
            db_exec(
                "UPDATE users SET full_name=?, username=?, is_admin=? WHERE tg_id=?",
                (full_name, uname, new_admin, tg_user.id),
            )
    if uname_low and should_be_admin:
        db_exec("DELETE FROM pending_admins WHERE username=?", (uname_low,))
    return db_one("SELECT * FROM users WHERE tg_id=?", (tg_user.id,))


def user_by_id(uid: int) -> Optional[sqlite3.Row]:
    """Ichki ID bo'yicha foydalanuvchini topish."""
    return db_one("SELECT * FROM users WHERE id=?", (uid,))


def find_user_by_query(query: str) -> Optional[sqlite3.Row]:
    """Admin qidiruvi uchun: Telegram ID, ichki #ID yoki @username bo'yicha topish."""
    q = query.strip()
    if q.startswith("@"):
        return db_one("SELECT * FROM users WHERE LOWER(username)=?", (q[1:].lower(),))
    if q.startswith("#") and q[1:].isdigit():
        return db_one("SELECT * FROM users WHERE id=?", (int(q[1:]),))
    if q.isdigit():
        row = db_one("SELECT * FROM users WHERE tg_id=?", (int(q),))
        return row or db_one("SELECT * FROM users WHERE id=?", (int(q),))
    return db_one("SELECT * FROM users WHERE LOWER(username)=?", (q.lower(),))


def is_admin_user(user: sqlite3.Row) -> bool:
    """Foydalanuvchi admin ekanligini tekshiradi."""
    if (user["username"] or "").lower() in SUPER_ADMIN_USERNAMES:
        return True
    return bool(user["is_admin"])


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


# --- Elektron pul tranzaksiyalari (xavfsiz va atomik) ---

def _record_tx_no_commit(
    user_id: Optional[int],
    amount: int,
    tx_type: str,
    order_id: Optional[int] = None,
    note: str = "",
) -> None:
    """Ichki funksiya: balansni o'zgartiradi va jurnalga yozadi (tranzaksiya ichida)."""
    if user_id is not None:
        db_conn.execute(
            "UPDATE users SET balance = balance + ? WHERE id=?",
            (amount, user_id),
        )
    db_conn.execute(
        "INSERT INTO transactions (user_id, amount, tx_type, order_id, note, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (user_id, amount, tx_type, order_id, note, now_ts()),
    )


async def create_order_with_escrow(
    client_id: int,
    title: str,
    description: str,
    deadline: str,
    price: int,
    attachment_file_id: str = "",
    attachment_type: str = "",
) -> tuple[Optional[int], bool, Optional[str]]:
    """
    Mijoz buyurtma yaratadi:
      - Agar elektron balansida mablag' yetarli bo'lsa -> pul darhol escrow'ga band qilinadi (escrow_paid=1).
      - Agar balansda pul bo'lmasa yoki yetmasa -> e'lon baribir yaratiladi (escrow_paid=0),
        mijoz to'lovni ish yakunlanguncha to'ldirib to'laydi!
    Natija: (order_id, escrow_paid, xato_matni).
    """
    async with money_lock:
        try:
            db_conn.execute("BEGIN IMMEDIATE")
            client = db_one("SELECT balance FROM users WHERE id=?", (client_id,))
            if not client:
                db_conn.rollback()
                return None, False, "Foydalanuvchi topilmadi."

            can_pay_now = client["balance"] >= price
            escrow_flag = 1 if can_pay_now else 0

            order_id = db_conn.insert_id(
                "INSERT INTO orders (client_id, title, description, attachment_file_id, attachment_type, "
                "deadline, price, escrow_paid, status, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', ?)",
                (
                    client_id,
                    title,
                    description,
                    attachment_file_id or "",
                    attachment_type or "",
                    deadline,
                    price,
                    escrow_flag,
                    now_ts(),
                ),
                commit=False,
            )

            if can_pay_now:
                _record_tx_no_commit(
                    client_id,
                    -price,
                    "escrow_hold",
                    order_id,
                    f"Buyurtma #{order_id} uchun band qilindi ({title[:30]})",
                )

            db_conn.commit()
            return order_id, can_pay_now, None
        except Exception as e:
            db_conn.rollback()
            log.exception("create_order_with_escrow xatosi: %s", e)
            return None, False, "Xatolik yuz berdi, qayta urinib ko'ring."


async def lock_escrow_for_order(order_id: int, client_id: int) -> tuple[bool, str]:
    """Balanssiz ochilgan buyurtma uchun keyinchalik mijoz balansidan pulni escrow'ga band qilish."""
    async with money_lock:
        try:
            db_conn.execute("BEGIN IMMEDIATE")
            order = db_one("SELECT * FROM orders WHERE id=? AND client_id=?", (order_id, client_id))
            if not order or order["status"] in ("completed", "cancelled"):
                db_conn.rollback()
                return False, "Buyurtma topilmadi yoki allaqachon yakunlangan."
            if order["escrow_paid"]:
                db_conn.rollback()
                return False, "Bu buyurtma to'lovi allaqachon band qilingan."
            _record_tx_no_commit(
                client_id,
                -order["price"],
                "escrow_hold",
                order_id,
                f"Buyurtma #{order_id} uchun to'lov band qilindi",
            )
            db_conn.execute("UPDATE orders SET escrow_paid=1 WHERE id=?", (order_id,))
            db_conn.commit()
            return True, ""
        except DB_INTEGRITY_ERRORS:
            db_conn.rollback()
            return False, "Elektron balansingizda mablag' yetarli emas! Avval hamyonni to'ldiring."
        except Exception as e:
            db_conn.rollback()
            return False, str(e)


async def cancel_order_and_refund(order_id: int, allowed_statuses: tuple = ("open",)) -> tuple[bool, bool]:
    """
    Buyurtmani bekor qiladi. Faqat escrow_paid=1 bo'lgan buyurtmalardagina pul mijoz balansiga qaytariladi!
    Natija: (bekor_qilindimi, pul_qaytarildimi).
    """
    async with money_lock:
        try:
            db_conn.execute("BEGIN IMMEDIATE")
            marks = ",".join("?" * len(allowed_statuses))
            order = db_one("SELECT * FROM orders WHERE id=?", (order_id,))
            if not order:
                db_conn.rollback()
                return False, False
            cur = db_conn.execute(
                f"UPDATE orders SET status='cancelled' WHERE id=? AND status IN ({marks})",
                (order_id, *allowed_statuses),
            )
            if cur.rowcount == 0:
                db_conn.rollback()
                return False, False

            refunded = False
            if order["escrow_paid"]:
                _record_tx_no_commit(
                    order["client_id"],
                    order["price"],
                    "escrow_refund",
                    order_id,
                    f"Buyurtma #{order_id} bekor qilindi — pul qaytarildi",
                )
                refunded = True

            db_conn.commit()
            return True, refunded
        except Exception:
            db_conn.rollback()
            raise


async def complete_order_and_payout(
    order_id: int,
    allowed_statuses: tuple = ("delivered",),
    rating: Optional[int] = None,
    review_text: str = "",
) -> tuple[str, Optional[tuple[int, int, bool, int, int, int]]]:
    """
    Buyurtmani yakunlaydi va pulni freelancerning elektron balansiga o'tkazadi.
    Agar buyurtma balanssiz ochilgan bo'lsa (escrow_paid=0), shu joyda mijoz balansidan yechib olinadi.
    Agar mijoz balansida pul yetmasa -> ('no_balance', None) qaytaradi.
    Muvaffaqiyatli bo'lsa -> ('ok', (sof_summa, komissiya, muzlatildimi, qoshilgan_ball, eski_daraja, yangi_daraja)).
    """
    async with money_lock:
        try:
            db_conn.execute("BEGIN IMMEDIATE")
            marks = ",".join("?" * len(allowed_statuses))
            order = db_one("SELECT * FROM orders WHERE id=?", (order_id,))
            if not order or not order["freelancer_id"]:
                db_conn.rollback()
                return "invalid", None

            # Agar buyurtma yaratilganda pul band qilinmagan bo'lsa, mijoz balansidan hozir yechamiz
            if not order["escrow_paid"]:
                client = db_one("SELECT balance FROM users WHERE id=?", (order["client_id"],))
                if not client or client["balance"] < order["price"]:
                    db_conn.rollback()
                    return "no_balance", None
                _record_tx_no_commit(
                    order["client_id"],
                    -order["price"],
                    "escrow_hold",
                    order_id,
                    f"Buyurtma #{order_id} yakunida mijoz balansidan yechildi",
                )
                db_conn.execute("UPDATE orders SET escrow_paid=1 WHERE id=?", (order_id,))

            cur = db_conn.execute(
                f"UPDATE orders SET status='completed', completed_at=? WHERE id=? AND status IN ({marks})",
                (now_ts(), order_id, *allowed_statuses),
            )
            if cur.rowcount == 0:
                db_conn.rollback()
                return "invalid", None

            fee, net = calc_commission(order["price"])
            fid = order["freelancer_id"]

            # Freelancer balansiga sof summani o'tkazamiz
            _record_tx_no_commit(
                fid,
                net,
                "order_payout",
                order_id,
                f"Buyurtma #{order_id} uchun to'lov",
            )
            # Platforma komissiyasini yozib qo'yamiz
            if fee > 0:
                _record_tx_no_commit(
                    None,
                    fee,
                    "commission",
                    order_id,
                    f"Buyurtma #{order_id} komissiyasi",
                )

            fl_before = db_one("SELECT trust_points FROM users WHERE id=?", (fid,))
            old_pts = fl_before["trust_points"] if fl_before else 0
            old_lvl = get_freelancer_level(old_pts)[0]

            db_conn.execute(
                "UPDATE users SET completed_orders = completed_orders + 1 WHERE id=?",
                (fid,),
            )

            was_frozen = False
            pts_delta = 0
            if rating is not None:
                # Ish birdaniga baho bilan yakunlansa (masalan, past baho holati)
                was_frozen, pts_delta = _apply_rating_and_penalty_no_commit(
                    order_id, fid, rating, review_text, base_already_added=False
                )
            else:
                # Mijoz ishni qabul qilgani uchun dastlabki +5 ishonchlilik bali beriladi
                pts_delta = 5
                db_conn.execute(
                    "UPDATE users SET trust_points = trust_points + ? WHERE id=?",
                    (pts_delta, fid),
                )

            fl_after = db_one("SELECT trust_points FROM users WHERE id=?", (fid,))
            new_lvl = get_freelancer_level(fl_after["trust_points"] if fl_after else 0)[0]

            db_conn.commit()
            return "ok", (net, fee, was_frozen, pts_delta, old_lvl, new_lvl)
        except Exception:
            db_conn.rollback()
            raise


def _apply_rating_and_penalty_no_commit(
    order_id: int,
    freelancer_id: int,
    stars: int,
    review_text: str = "",
    base_already_added: bool = True,
) -> tuple[bool, int]:
    """
    Ichki funksiya: bahoni saqlaydi, ishonchlilik ballarini yangilaydi va
    agar baho juda past bo'lsa, freelancer hisobini freeze_days (3 kun) ga muzlatadi.
    Qaytaradi: (muzlatildimi, ball_ozgarishi).
    """
    db_conn.execute(
        "UPDATE orders SET rating=?, review_text=? WHERE id=?",
        (stars, review_text, order_id),
    )
    db_conn.execute(
        "UPDATE users SET rating_sum = rating_sum + ?, rating_count = rating_count + 1 WHERE id=?",
        (stars, freelancer_id),
    )
    low_max = get_int_setting("low_rating_max")

    # Yulduzlarga qarab ishonchlilik darajasi ballarini hisoblash:
    # 5 yulduz = jami +15 ball | 4 yulduz = jami +10 ball | 3 yulduz = jami +5 ball | 1-2 yulduz = -10 ball jazo
    if stars <= low_max:
        pts_delta = -15 if base_already_added else -10
    elif stars == 5:
        pts_delta = 10 if base_already_added else 15
    elif stars == 4:
        pts_delta = 5 if base_already_added else 10
    else:
        pts_delta = 0 if base_already_added else 5

    cur_pts = db_one("SELECT trust_points FROM users WHERE id=?", (freelancer_id,))["trust_points"]
    updated_pts = max(0, cur_pts + pts_delta)
    actual_delta = updated_pts - cur_pts
    db_conn.execute("UPDATE users SET trust_points=? WHERE id=?", (updated_pts, freelancer_id))

    if stars <= low_max:
        freeze_days = get_int_setting("freeze_days")
        base_time = max(
            now_ts(),
            db_one("SELECT frozen_until FROM users WHERE id=?", (freelancer_id,))["frozen_until"],
        )
        freeze_until = base_time + freeze_days * 86400
        db_conn.execute(
            "UPDATE users SET frozen_until=?, freeze_count = freeze_count + 1 WHERE id=?",
            (freeze_until, freelancer_id),
        )
        return True, actual_delta
    return False, actual_delta


async def rate_completed_order(
    order_id: int, stars: int, review_text: str = ""
) -> Optional[tuple[bool, int, int, int]]:
    """
    Qabul qilingan buyurtmaga baho qo'yish, ishonchlilik darajasini oshirish va kerak bo'lsa jazo qo'llash.
    Qaytaradi: (muzlatildimi, ball_ozgarishi, eski_daraja, yangi_daraja).
    """
    async with money_lock:
        try:
            db_conn.execute("BEGIN IMMEDIATE")
            order = db_one("SELECT * FROM orders WHERE id=?", (order_id,))
            if not order or order["status"] != "completed" or order["rating"] is not None:
                db_conn.rollback()
                return None
            fid = order["freelancer_id"]
            old_pts = db_one("SELECT trust_points FROM users WHERE id=?", (fid,))["trust_points"]
            old_lvl = get_freelancer_level(old_pts)[0]

            was_frozen, pts_delta = _apply_rating_and_penalty_no_commit(
                order_id, fid, stars, review_text, base_already_added=True
            )
            new_pts = db_one("SELECT trust_points FROM users WHERE id=?", (fid,))["trust_points"]
            new_lvl = get_freelancer_level(new_pts)[0]

            db_conn.commit()
            return was_frozen, pts_delta, old_lvl, new_lvl
        except Exception:
            db_conn.rollback()
            raise


async def approve_topup(topup_id: int, admin_id: int) -> Optional[sqlite3.Row]:
    """Admin to'ldirish chekini tasdiqlaganda mijoz elektron balansini oshiradi."""
    async with money_lock:
        try:
            db_conn.execute("BEGIN IMMEDIATE")
            t = db_one("SELECT * FROM topups WHERE id=?", (topup_id,))
            if not t or t["status"] != "pending":
                db_conn.rollback()
                return None
            cur = db_conn.execute(
                "UPDATE topups SET status='approved', processed_by=?, processed_at=? WHERE id=? AND status='pending'",
                (admin_id, now_ts(), topup_id),
            )
            if cur.rowcount == 0:
                db_conn.rollback()
                return None
            _record_tx_no_commit(
                t["user_id"],
                t["amount"],
                "topup",
                None,
                f"Hisob to'ldirildi (so'rov #{topup_id})",
            )
            db_conn.commit()
            return t
        except Exception:
            db_conn.rollback()
            raise


async def create_withdraw_request(user_id: int, amount: int, card_info: str) -> Optional[int]:
    """Pul yechish so'rovi yaratilganda balansdan summani darhol band qiladi."""
    async with money_lock:
        try:
            db_conn.execute("BEGIN IMMEDIATE")
            _record_tx_no_commit(
                user_id,
                -amount,
                "withdraw_hold",
                None,
                f"Kartaga yechish so'rovi ({card_info[:25]})",
            )
            wd_id = db_conn.insert_id(
                "INSERT INTO withdrawals (user_id, amount, card_info, status, created_at) "
                "VALUES (?, ?, ?, 'pending', ?)",
                (user_id, amount, card_info, now_ts()),
                commit=False,
            )
            db_conn.commit()
            return wd_id
        except DB_INTEGRITY_ERRORS:
            db_conn.rollback()
            return None
        except Exception:
            db_conn.rollback()
            raise


async def reject_withdraw_request(wd_id: int, admin_id: int) -> Optional[sqlite3.Row]:
    """Pul yechish so'rovi rad etilganda pulni foydalanuvchi balansiga qaytaradi."""
    async with money_lock:
        try:
            db_conn.execute("BEGIN IMMEDIATE")
            w = db_one("SELECT * FROM withdrawals WHERE id=?", (wd_id,))
            if not w or w["status"] != "pending":
                db_conn.rollback()
                return None
            cur = db_conn.execute(
                "UPDATE withdrawals SET status='rejected', processed_by=?, processed_at=? WHERE id=? AND status='pending'",
                (admin_id, now_ts(), wd_id),
            )
            if cur.rowcount == 0:
                db_conn.rollback()
                return None
            _record_tx_no_commit(
                w["user_id"],
                w["amount"],
                "withdraw_refund",
                None,
                f"Yechish so'rovi #{wd_id} rad etildi — pul qaytarildi",
            )
            db_conn.commit()
            return w
        except Exception:
            db_conn.rollback()
            raise


async def admin_adjust_balance(user_id: int, delta: int, note: str) -> tuple[bool, str]:
    """Admin tomonidan foydalanuvchi elektron balansiga bevosita pul qo'shish yoki ayirish."""
    async with money_lock:
        try:
            db_conn.execute("BEGIN IMMEDIATE")
            tx_type = "admin_add" if delta >= 0 else "admin_sub"
            _record_tx_no_commit(user_id, delta, tx_type, None, note)
            db_conn.commit()
            return True, ""
        except DB_INTEGRITY_ERRORS:
            db_conn.rollback()
            return False, "Foydalanuvchi balansi manfiy bo'lib qolishi mumkin emas!"
        except Exception as e:
            db_conn.rollback()
            return False, str(e)


# ==.::Tugmalar va Klaviaturalar:.==

BTN_NEW_ORDER = "📝 Buyurtma berish"
BTN_MY_ORDERS = "📦 Buyurtmalarim"
BTN_WALLET = "💰 Elektron hamyon"
BTN_FREELANCER = "👨‍💻 Freelancer bo'limi"
BTN_RULES = "ℹ️ Qoidalar va Yordam"
BTN_ADMIN_PANEL = "🔐 Admin panel"
BTN_CANCEL = "❌ Bekor qilish"

ALL_MENU_BUTTONS = {
    BTN_NEW_ORDER,
    BTN_MY_ORDERS,
    BTN_WALLET,
    BTN_FREELANCER,
    BTN_RULES,
    BTN_ADMIN_PANEL,
}

ORDER_STATUS_TEXT = {
    "open": "🟢 Kanalda ochiq (freelancer kutilmoqda)",
    "in_progress": "🛠 Freelancer ishlamoqda",
    "delivered": "📤 Ish topshirildi (mijoz tekshirmoqda)",
    "completed": "✅ Yakunlangan",
    "cancelled": "❌ Bekor qilingan",
}


def main_menu_kb(user: sqlite3.Row) -> ReplyKeyboardMarkup:
    """Foydalanuvchi roliga mos asosiy menyu tugmalarini qaytaradi."""
    rows = [
        [KeyboardButton(text=BTN_NEW_ORDER), KeyboardButton(text=BTN_MY_ORDERS)],
        [KeyboardButton(text=BTN_WALLET), KeyboardButton(text=BTN_FREELANCER)],
        [KeyboardButton(text=BTN_RULES)],
    ]
    if is_admin_user(user):
        rows.append([KeyboardButton(text=BTN_ADMIN_PANEL)])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def cancel_kb() -> ReplyKeyboardMarkup:
    """Jarayonni bekor qilish klaviaturasi."""
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=BTN_CANCEL)]],
        resize_keyboard=True,
    )


def ikb(*rows: list[tuple[str, str]]) -> InlineKeyboardMarkup:
    """Inline klaviatura yasash uchun qulay yordamchi funksiya."""
    inline_rows = []
    for row in rows:
        btns = []
        for text, data in row:
            if data.startswith("http://") or data.startswith("https://"):
                btns.append(InlineKeyboardButton(text=text, url=data))
            else:
                btns.append(InlineKeyboardButton(text=text, callback_data=data))
        inline_rows.append(btns)
    return InlineKeyboardMarkup(inline_keyboard=inline_rows)


# ==.::FSM Holatlari (Jarayon Bosqichlari):.==

class TopUpState(StatesGroup):
    """Mijoz elektron hamyonini to'ldirish bosqichlari."""
    amount = State()
    receipt = State()


class WithdrawState(StatesGroup):
    """Elektron hamyondan pul yechib olish bosqichlari."""
    amount = State()
    card_info = State()


class NewOrderState(StatesGroup):
    """Mijoz yangi buyurtma qoldirish bosqichlari."""
    title = State()
    description = State()
    deadline = State()
    price = State()
    confirm = State()


class FreelancerRegState(StatesGroup):
    """Freelancer bo'lib ro'yxatdan o'tish va tahrirlash bosqichlari."""
    skills = State()
    bio = State()


class DeliverWorkState(StatesGroup):
    """Freelancer tayyor ishni botga yuklash bosqichi."""
    file_or_text = State()


class RevisionRequestState(StatesGroup):
    """Mijoz qayta ishlashga (tuzatishga) qaytarish bosqichi."""
    comment = State()


class ChatRelayState(StatesGroup):
    """Mijoz va freelancer o'rtasida bot orqali anonim xabar yuborish."""
    message = State()


class DislikeReviewState(StatesGroup):
    """Mijoz ish yoqmaganida past baho sababi va jazo berish."""
    reason = State()


class AdminActionState(StatesGroup):
    """Admin panel ichidagi kiritish amallari uchun holatlar."""
    search_user = State()
    balance_delta = State()
    freeze_days = State()
    edit_setting = State()
    add_admin = State()
    broadcast = State()


# Asosiy menyu routeri (har doim FSM holatlaridan ustun turadi) va jarayonlar routeri
menu_router = Router()
router = Router()


# ==.::Umumiy Bo'lim (Start, Profil, Yordam):.==

def check_blocked(user: sqlite3.Row) -> Optional[str]:
    """Agar foydalanuvchi admin tomonidan bloklangan bo'lsa ogohlantirish matnini qaytaradi."""
    if user["is_blocked"] and not is_admin_user(user):
        return (
            "🚫 <b>Sizning hisobingiz admin tomonidan bloklangan.</b>\n"
            "Murojaat uchun admin: @tradecoder_997"
        )
    return None


@menu_router.message(CommandStart(deep_link=True))
async def cmd_start_deeplink(message: Message, command: CommandObject, state: FSMContext, bot: Bot):
    """Kanaldagi 'Buyurtmani olish' tugmasidan kelgan foydalanuvchini kutib oladi."""
    await state.clear()
    user = ensure_user(message.from_user)
    blocked_msg = check_blocked(user)
    if blocked_msg:
        await message.answer(blocked_msg)
        return

    args = (command.args or "").strip()
    if args.startswith("order_") and args[6:].isdigit():
        order_id = int(args[6:])
        await message.answer("📋 Buyurtma tafsilotlari yuklanmoqda...", reply_markup=main_menu_kb(user))
        await send_order_card(bot, message.chat.id, user, order_id)
        return

    await send_welcome(message, user)


@menu_router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    """Oddiy /start buyrug'i uchun xush kelibsiz xabari."""
    await state.clear()
    user = ensure_user(message.from_user)
    blocked_msg = check_blocked(user)
    if blocked_msg:
        await message.answer(blocked_msg)
        return
    await send_welcome(message, user)


async def send_welcome(message: Message, user: sqlite3.Row):
    """Asosiy tanishtiruv oynasi."""
    role_badge = "👑 Admin" if is_admin_user(user) else ("👨‍💻 Freelancer" if user["is_freelancer"] else "👤 Mijoz")
    freeze_note = ""
    if is_user_frozen(user):
        freeze_note = (
            f"\n\n❄️ <b>Diqqat:</b> Hisobingiz past baho sababli "
            f"<b>{fmt_time(user['frozen_until'])}</b> gacha muzlatilgan "
            f"(qoldi: {fmt_remaining(user['frozen_until'])})."
        )

    text = (
        f"Assalomu alaykum, <b>{esc(user['full_name'])}</b>! 👋\n"
        f"<b>Freelancer Xizmati</b> rasmiy botiga xush kelibsiz.\n\n"
        f"🪪 Holatingiz: <b>{role_badge}</b>\n"
        f"💰 Elektron balansingiz: <b>{fmt_money(user['balance'])}</b>\n"
        f"📢 Buyurtmalar kanali: {CHANNEL_LINK}"
        f"{freeze_note}\n\n"
        f"🔹 <b>Mijoz bo'lsangiz:</b> Elektron hamyonni to'ldiring va «{BTN_NEW_ORDER}» tugmasi orqali buyurtma qoldiring.\n"
        f"🔹 <b>Freelancer bo'lsangiz:</b> «{BTN_FREELANCER}» orqali ro'yxatdan o'ting va kanaldagi buyurtmalarni olib ishlang!"
    )
    await message.answer(text, reply_markup=main_menu_kb(user), disable_web_page_preview=True)


@menu_router.message(Command("cancel"))
@menu_router.message(F.text == BTN_CANCEL)
async def cmd_cancel(message: Message, state: FSMContext):
    """Har qanday davom etayotgan kiritish jarayonini bekor qiladi."""
    await state.clear()
    user = ensure_user(message.from_user)
    await message.answer("❌ Amal bekor qilindi. Asosiy menyudasiz.", reply_markup=main_menu_kb(user))


@menu_router.message(F.text == BTN_RULES)
async def show_rules_and_help(message: Message, state: FSMContext):
    """Platforma qoidalari, to'lov tizimi va jazo tartibini tushuntiradi."""
    await state.clear()
    user = ensure_user(message.from_user)
    comm = get_int_setting("commission_percent")
    freeze_days = get_int_setting("freeze_days")
    low_max = get_int_setting("low_rating_max")

    text = (
        "📖 <b>PLATFORMA QOIDALARI VA ISHLASH TARTIBI</b>\n\n"
        "1️⃣ <b>Elektron pul tizimi:</b>\n"
        "• Mijoz avval «💰 Elektron hamyon» bo'limida ko'rsatilgan karta raqamiga pul o'tkazib chek yuboradi.\n"
        "• Admin tekshirib tasdiqlagach, mijozning elektron balansi to'ldiriladi.\n"
        "• Barcha hisob-kitoblar bot ichida xavfsiz elektron pul orqali amalga oshiriladi.\n\n"
        "2️⃣ <b>Buyurtma berish va olish:</b>\n"
        f"• Mijoz balansida pul bo'lmasa ham buyurtma e'lonini {CHANNEL_LINK} kanaliga joylay oladi!\n"
        "• Agar mijoz balansida pul yetarli bo'lsa, summa darhol escrow'da band qilinadi; aks holda mijoz ishni qabul qilishdan oldin hamyonini to'ldiradi.\n"
        "• Kanaldan birinchi bo'lib buyurtmani olgan freelancer darhol ishni boshlaydi.\n\n"
        "3️⃣ <b>Muloqot, ishni topshirish va Freelancer Darajalari:</b>\n"
        "• Mijoz va freelancer shaxsiy kontakt almashmasdan, <b>faqat bot orqali</b> yozishadi.\n"
        f"• Freelancer tayyor ishni botga yuklaydi. Mijoz «✅ Qabul qilish» tugmasini bosgach, pul ({comm}% xizmat komissiyasi ayrilgan holda) freelancerning yechib olinadigan hisobiga tushadi.\n"
        "• 🏅 <b>Ishonchlilik darajasi:</b> Sifatli topshirilgan har bir ish uchun freelancerga ishonchlilik ballari qo'shilib, darajasi oshib boradi:\n"
        "  🌱 1-daraja: Boshlang'ich (0+ ball)\n"
        "  🥉 2-daraja: Tajribali (30+ ball)\n"
        "  🥈 3-daraja: Ishonchli Usta ✅ (80+ ball)\n"
        "  🥇 4-daraja: Ekspert 🛡 (180+ ball)\n"
        "  💎 5-daraja: Elita / Pro 👑 (350+ ball)\n\n"
        "4️⃣ <b>Jazo va qonunlar (MUHIM!):</b>\n"
        f"• Agar freelancerning ishi mijozga yoqmasa va mijoz <b>juda past baho (1⭐ yoki {low_max}⭐)</b> qo'ysa:\n"
        f"  — Freelancerning hisobi avtomatik <b>{freeze_days} kunga muzlatiladi</b>.\n"
        f"  — Muzlatilgan {freeze_days} kun davomida freelancer yangi buyurtma ololmaydi va hisobidan pul yecha olmaydi.\n"
        "  — Mijozga pullar qaytarilmaydi (pul freelancer hisobida 3 kun muzlab turadi).\n\n"
        "👨‍💼 <b>Bosh admin:</b> @tradecoder_997"
    )
    await message.answer(text, reply_markup=main_menu_kb(user), disable_web_page_preview=True)


# ==.::Elektron Hamyon Bo'limi:.==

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


async def send_wallet_overview(target_msg: Message, user: sqlite3.Row):
    """Hamyon haqida batafsil ma'lumot chiqaradi."""
    # Mijoz sifatida buyurtmalarda band pullar va hali to'lanmagan faol buyurtmalar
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

    # Freelancer sifatida kutilayotgan daromad
    fl_orders = db_all(
        "SELECT price FROM orders WHERE freelancer_id=? AND status IN ('in_progress', 'delivered')",
        (user["id"],),
    )
    fl_pending = sum(calc_commission(r["price"])[1] for r in fl_orders)

    # Yechishda kutilayotgan so'rovlar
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

    topup_id = db_conn.insert_id(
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

    # Barcha adminlarga chek va tasdiqlash tugmalarini yuboramiz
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
    await message.answer("⚠️ Iltimos, to'lov chekining <b>rasmini (skrinshot)</b> yoki faylini yuboring (bekor qilish uchun: ❌ Bekor qilish).")


# --- Elektron balansdan pul yechib olish (Freelancer / Mijoz) ---

@router.callback_query(F.data == "wal:withdraw")
async def cb_withdraw_start(call: CallbackQuery, state: FSMContext):
    """Pul yechishni boshlash (muzlatilgan hisoblarga ruxsat berilmaydi!)."""
    user = ensure_user(call.from_user)
    if check_blocked(user):
        await call.answer("Hisobingiz bloklangan!", show_alert=True)
        return

    # 3 kunlik muzlatish jazosi tekshiruvi!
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
        await message.answer("❄️ Hisobingiz muzlatilganligi sababli pul yechib bo'lmaydi.", reply_markup=main_menu_kb(user))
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


# ==.::Mijoz Bo'limi:.==

def safe_desc_html(text: str, max_chars: int = 2400) -> str:
    """Uzun tavsiflarni Telegram 4096 belgilik limitidan oshib ketmasligi uchun xavfsiz formatlaydi."""
    raw = str(text or "").strip()
    if len(raw) > max_chars:
        return esc(raw[:max_chars]) + "…"
    return esc(raw)


def deadline_kb() -> ReplyKeyboardMarkup:
    """Muddatni tez tanlash yoki qo'lda yozish uchun qulay klaviatura."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="1 kun"), KeyboardButton(text="3 kun"), KeyboardButton(text="5 kun")],
            [KeyboardButton(text="1 hafta"), KeyboardButton(text=BTN_CANCEL)],
        ],
        resize_keyboard=True,
    )


def format_channel_post(order: sqlite3.Row) -> str:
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

    header = f"🆕 <b>YANGI BUYURTMA #{order['id']}</b>" if status == "open" else f"🔒 <b>BUYURTMA #{order['id']} ({ORDER_STATUS_TEXT.get(status, status)})</b>"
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
    try:
        sent = await bot.send_message(
            chat_id=channel_id,
            text=format_channel_post(order),
            reply_markup=ikb([
                ("🚀 Buyurtmani olish", f"https://t.me/{BOT_USERNAME}?start=order_{order_id}")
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
    try:
        markup = None
        if order["status"] == "open":
            markup = ikb([("🚀 Buyurtmani olish", f"https://t.me/{BOT_USERNAME}?start=order_{order_id}")])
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


def order_confirm_kb() -> InlineKeyboardMarkup:
    """Buyurtmani tasdiqlash va e'lon qilish inline tugmalari."""
    return ikb([
        ("✅ Tasdiqlash va Kanalga chiqarish", "client:pub_ok"),
        ("❌ Bekor qilish", "client:pub_no"),
    ])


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
                f"Iltimos, @{BOT_USERNAME} botini {CHANNEL_LINK} kanaliga <b>Admin</b> qilib qo'shing (xabar joylash va tahrirlash huquqi bilan), "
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


async def send_order_card(bot: Bot, chat_id: int, user: sqlite3.Row, order_id: int):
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
        # Kanaldan yoki ro'yxatdan kirgan freelancer / nomzod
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


# ==.::Freelancer Bo'limi:.==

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


async def send_freelancer_profile(target_msg: Message, user: sqlite3.Row):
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
    user = ensure_user(call.from_user)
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
    await call.message.answer("🟢 <b>Hozirda ochiq turgan buyurtmalar:</b>\nTanlab batafsil ko'ring:", reply_markup=ikb(*rows))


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

    # 1. Buyurtmani ko'rish
    if action == "view":
        await call.answer()
        await send_order_card(bot, call.message.chat.id, user, order_id)

    # 2. Freelancer kanaldagi buyurtmani oladi va darhol ishni boshlaydi!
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

        # Atomik yangilash: bir vaqtda ikki freelancer bossa faqat birinchisiga beriladi!
        cur = db_exec(
            "UPDATE orders SET status='in_progress', freelancer_id=?, taken_at=? "
            "WHERE id=? AND status='open'",
            (user["id"], now_ts(), order_id),
        )
        if cur.rowcount == 0:
            await call.answer("Kechikdingiz! Buyurtma boshqa freelancer tomonidan olindi yoki yopilgan.", show_alert=True)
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

        # Mijozga bildirishnoma yuboramiz (freelancerning ishonchlilik darajasi bilan!)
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

    # 2b. Mijoz balanssiz ochilgan buyurtma to'lovini oldindan band qilishi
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

    # 3. Mijoz hali olinmagan buyurtmasini bekor qiladi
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

    # 4. Freelancer tayyor ishni bot orqali yuklaydi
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

    # 5. Mijoz ishni qabul qiladi -> pul freelancerga yechib olinadigan holatga o'tadi va daraja oshadi!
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
                lvl_up_msg = f"\n\n🎊 <b>YANGI DARAJA!</b> Tabriklaymiz, siz <b>{format_level_badge(fl)}</b> maqomiga ko'tarildingiz!"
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

    # 6. Mijoz qayta ishlashni (tuzatishni) so'raydi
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

    # 7. Mijozga ish umuman yoqmadi -> Past baho va 3 kunlik muzlatish jazosi!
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

    # 8. Yakunlangan buyurtmani baholash oynasini ochish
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

    # Avval mijozga ogohlantirish va so'ngra ishning o'zini nusxalab (anonim) yuboramiz
    try:
        await bot.send_message(
            client["tg_id"],
            f"📤 <b>Buyurtma #{order_id} ({esc(order['title'])}) bo'yicha freelancer tayyor ishni yukladi!</b>\n"
            f"Quyidagi xabarda topshirilgan ish bilan tanishing:",
        )
        await message.copy_to(client["tg_id"])
    except Exception as e:
        log.error("Tayyor ish mijozga yetkazilmadi (#%s): %s", order_id, e)
        await message.answer("⚠️ Xatolik: Mijoz botni bloklagan bo'lishi mumkin. Admin (@tradecoder_997) ga xabar berildi.")
        await notify_all_admins(bot, f"⚠️ Buyurtma #{order_id}: Freelancer ish yukladi, lekin mijozga yuborib bo'lmadi ({esc(e)}).")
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


# ==.::Muloqot Bo'limi (Mijoz va Freelancer Aloqasi):.==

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


# ==.::Jazo va Qonunlar Bo'limi (Baholash va Muzlatish):.==

def rating_keyboard(order_id: int) -> InlineKeyboardMarkup:
    """1 dan 5 yulduzgacha baholash tugmalari (1 va 2 yulduz — jazo beradi)."""
    return ikb(
        [("⭐ 1 (Jazo)", f"rate:{order_id}:1"), ("⭐⭐ 2 (Jazo)", f"rate:{order_id}:2")],
        [("⭐⭐⭐ 3", f"rate:{order_id}:3"), ("⭐⭐⭐⭐ 4", f"rate:{order_id}:4"), ("⭐⭐⭐⭐⭐ 5", f"rate:{order_id}:5")],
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


# ==.::Admin Bo'limi (Admin Panel va Boshqaruv):.==

def admin_panel_kb() -> InlineKeyboardMarkup:
    """Admin panelning barcha boshqaruv bo'limlari tugmalari."""
    pending_topups = db_one("SELECT COUNT(*) AS c FROM topups WHERE status='pending'")["c"]
    pending_wds = db_one("SELECT COUNT(*) AS c FROM withdrawals WHERE status='pending'")["c"]
    active_orders = db_one("SELECT COUNT(*) AS c FROM orders WHERE status IN ('open','in_progress','delivered')")["c"]
    frozen_users = db_one("SELECT COUNT(*) AS c FROM users WHERE frozen_until > ?", (now_ts(),))["c"]

    return ikb(
        [("📊 To'liq statistika", "adm:stats")],
        [
            (f"📥 To'ldirishlar ({pending_topups})", "adm:topups_list"),
            (f"📤 Yechishlar ({pending_wds})", "adm:wds_list"),
        ],
        [
            ("💳 Foydalanuvchi va Balans", "adm:user_search"),
            (f"❄️ Muzlatilganlar ({frozen_users})", "adm:frozen_list"),
        ],
        [
            (f"📦 Buyurtmalar ({active_orders} faol)", "adm:orders_list"),
            ("⚙️ Tizim sozlamalari", "adm:settings"),
        ],
        [
            ("👑 Adminlar boshqaruvi", "adm:admins"),
            ("📢 Kanalni tekshirish", "adm:check_channel"),
        ],
        [("📨 Barchaga e'lon yuborish", "adm:broadcast")],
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


def render_admin_user_card(u: sqlite3.Row) -> tuple[str, InlineKeyboardMarkup]:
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

    # --- Admin bosh menyu / Statistika ---
    if action in ("home", "stats"):
        await state.clear()
        await call.answer()
        text = await get_admin_stats_text()
        try:
            await call.message.edit_text(text, reply_markup=admin_panel_kb())
        except Exception:
            await call.message.answer(text, reply_markup=admin_panel_kb())

    # --- Balans to'ldirish so'rovlarini ko'rish va tasdiqlash ---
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

    # --- Pul yechish so'rovlarini ko'rish va tasdiqlash ---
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
            await mark_admin_card_done(call, f"❌ <b>Rad etildi (pul balansga qaytdi)</b> — Admin: {esc(admin['full_name'])}")
            u = user_by_id(w["user_id"])
            if u:
                await safe_send(
                    bot,
                    u["tg_id"],
                    f"❌ <b>Pul yechish so'rovingiz (#{wd_id}) rad etildi.</b>\n"
                    f"💵 <b>{fmt_money(w['amount'])}</b> elektron balansingizga qaytarildi.",
                )

    # --- Foydalanuvchi qidirish, Balans o'zgartirish, Muzlatish / Bloklash ---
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
        await call.message.answer("❄️ Foydalanuvchini <b>necha kunga</b> muzlatmoqchisiz? Kun sonini yozing:", reply_markup=cancel_kb())

    elif action == "unfreeze":
        uid = int(parts[2])
        db_exec("UPDATE users SET frozen_until=0 WHERE id=?", (uid,))
        u = user_by_id(uid)
        await call.answer("Muzlatish olib tashlandi! ☀️")
        if u:
            await safe_send(bot, u["tg_id"], "☀️ <b>Xushxabar!</b> Hisobingizdagi muzlatish cheklovi admin tomonidan olib tashlandi.")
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

    # --- Buyurtmalar boshqaruvi ---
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
        await call.message.edit_text("📦 <b>So'nggi 15 ta buyurtma (boshqarish uchun tanlang):</b>", reply_markup=ikb(*kb_rows))

    elif action == "ord_view":
        oid = int(parts[2])
        o = db_one("SELECT * FROM orders WHERE id=?", (oid,))
        await call.answer()
        if not o:
            return
        cl = user_by_id(o["client_id"])
        fl = user_by_id(o["freelancer_id"]) if o["freelancer_id"] else None
        fl_info = f"{esc(fl['full_name'])} — {format_level_badge(fl)} (ID: <code>{fl['tg_id']}</code>)" if fl else "Hali olinmagan"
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
            await call.answer("Mijoz balansida pul yo'q (escrow to'lanmagan)! Avval mijoz balansini to'ldiring.", show_alert=True)
            return
        if status_code != "ok" or payload is None:
            await call.answer("Yakunlab bo'lmadi!", show_alert=True)
            return
        net = payload[0]
        await call.answer("Pul freelancerga o'tkazildi!")
        if o and o["freelancer_id"]:
            fl = user_by_id(o["freelancer_id"])
            if fl:
                await safe_send(bot, fl["tg_id"], f"⚖️ Admin qarori bilan buyurtma #{oid} yakunlandi va {fmt_money(net)} balansingizga tushdi.")
        await call.message.edit_text(f"✅ Buyurtma #{oid} majburiy yakunlandi, pul freelancerga o'tdi.", reply_markup=admin_panel_kb())

    # --- Tizim sozlamalari (Karta raqami, Komissiya %, Muzlatish muddati, Kanal) ---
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

    # --- Adminlar boshqaruvi ---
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

    # --- Kanalga ulanishni tekshirish ---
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
            await call.answer("Kanalda muammo bor!", show_alert=True)
            await call.message.answer(
                f"⚠️ <b>Kanal tekshiruvida xatolik:</b> <code>{esc(e)}</code>\n\n"
                f"Iltimos, @{BOT_USERNAME} botini {CHANNEL_LINK} kanaliga <b>Admin</b> sifatida qo'shing va «Xabar joylash» hamda «Xabarlarni tahrirlash» ruxsatlarini yoqing!"
            )

    # --- Barcha foydalanuvchilarga e'lon yuborish ---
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
        await message.answer("⚠️ Bunday foydalanuvchi topilmadi (u kamida bir marta botga /start bosgan bo'lishi kerak). Qayta kiriting yoki ❌ Bekor qilish bosing:")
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
        await safe_send(bot, u["tg_id"], f"❄️ Admin tomonidan hisobingiz <b>{days} kunga</b> ({fmt_time(until)} gacha) muzlatildi.")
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
            await asyncio.sleep(0.04)  # Telegram flood limitidan himoya
        except Exception:
            pass

    await message.answer(
        f"📨 E'lon <b>{sent_ok} / {len(users)}</b> ta foydalanuvchiga muvaffaqiyatli yetkazildi!",
        reply_markup=main_menu_kb(admin),
    )


# ==.::Avtomatik Fon Vazifalari va Botni Ishga Tushirish:.==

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
        db_mode = "postgresql" if (db_conn and db_conn.is_postgres) else "sqlite"
        return web.json_response(
            {
                "ok": True,
                "service": "freelancer-telegram-bot",
                "bot": f"@{BOT_USERNAME}" if BOT_USERNAME else "starting",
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


async def main():
    """Botni polling rejimida (va bulutda health-check port bilan) ishga tushirish."""
    global BOT_USERNAME

    if not BOT_TOKEN:
        raise RuntimeError(
            "BOT_TOKEN topilmadi! Lokal .env fayliga yoki serverning Environment Variables bo'limiga BOT_TOKEN kiriting."
        )

    # 1. Ma'lumotlar bazasini tayyorlash (DATABASE_URL bo'lsa PostgreSQL, bo'lmasa SQLite)
    init_db()

    # 2. Render / Koyeb uchun 24/7 health-check web portni darhol ochish (server timeout bermasligi uchun)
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
    BOT_USERNAME = me.username or ""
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

    db_label = "PostgreSQL (DATABASE_URL)" if (db_conn and db_conn.is_postgres) else f"SQLite ({DB_PATH})"
    log.info("====================================================")
    log.info("Freelancer Bot ishga tushdi! Username: @%s", BOT_USERNAME)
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
        if db_conn:
            db_conn.close()


if __name__ == "__main__":
    asyncio.run(main())
