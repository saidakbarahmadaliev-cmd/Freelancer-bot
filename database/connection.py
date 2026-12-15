"""
PostgreSQL (Neon / Supabase) va SQLite ikki rejimli baza ulanishi, sozlamalar va FSM xotira.
"""

import asyncio
import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Mapping, Optional

from aiogram.fsm.state import State
from aiogram.fsm.storage.base import BaseStorage, StateType, StorageKey

import config.settings as cfg
from config.settings import SUPER_ADMIN_USERNAMES, log
from database.schemas import DEFAULT_SETTINGS, SCHEMA_POSTGRES_SQL, SCHEMA_SQL

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:  # pragma: no cover
    psycopg = None
    dict_row = None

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

    def __init__(self, database_url: str = "", sqlite_path: Optional[Path] = None):
        self.database_url = database_url.strip()
        self.sqlite_path = sqlite_path or cfg.DB_PATH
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


def get_db() -> DatabaseAdapter:
    """Faol DatabaseAdapter obyektini qaytaradi."""
    if db_conn is None:
        raise RuntimeError("Ma'lumotlar bazasi hali ishga tushirilmagan (init_db chaqirilmagan)!")
    return db_conn


def init_db(database_url: Optional[str] = None, sqlite_path: Optional[Path] = None) -> DatabaseAdapter:
    """Ma'lumotlar bazasini (PostgreSQL yoki SQLite) ishga tushiradi va standart sozlamalarni yozadi."""
    global db_conn
    url = cfg.DATABASE_URL if database_url is None else database_url
    path = cfg.DB_PATH if sqlite_path is None else sqlite_path
    db_conn = DatabaseAdapter(database_url=url, sqlite_path=path)

    if db_conn.is_postgres:
        db_conn.executescript(SCHEMA_POSTGRES_SQL)
        for tbl in ("users", "orders", "deliveries", "order_messages", "topups", "withdrawals", "transactions"):
            db_conn.execute(
                f"SELECT setval(pg_get_serial_sequence('{tbl}', 'id'), "
                f"COALESCE((SELECT MAX(id) FROM {tbl}), 1), (SELECT COUNT(*) > 0 FROM {tbl}))"
            )
    else:
        db_conn.executescript(SCHEMA_SQL)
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

    for k, v in DEFAULT_SETTINGS.items():
        db_conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT (key) DO NOTHING",
            (k, v),
        )
    for uname in SUPER_ADMIN_USERNAMES:
        db_conn.execute(
            "INSERT INTO pending_admins (username) VALUES (?) ON CONFLICT (username) DO NOTHING",
            (uname.lower(),),
        )
    db_conn.commit()
    return db_conn


def close_db() -> None:
    """Ma'lumotlar bazasi ulanishini xavfsiz yopadi."""
    global db_conn
    if db_conn is not None:
        db_conn.close()
        db_conn = None


def db_one(sql: str, args: tuple = ()) -> Optional[Any]:
    """Bazadan bitta qatorni o'qib olish."""
    cur = get_db().execute(sql, args)
    return cur.fetchone()


def db_all(sql: str, args: tuple = ()) -> list[Any]:
    """Bazadan bir nechta qatorlarni o'qib olish."""
    cur = get_db().execute(sql, args)
    return cur.fetchall()


def db_exec(sql: str, args: tuple = ()) -> Any:
    """Bazaga o'zgartirish kiritish va saqlash (commit)."""
    conn = get_db()
    cur = conn.execute(sql, args)
    conn.commit()
    return cur


def db_insert_id(sql: str, args: tuple = (), commit: bool = True) -> int:
    """Yangi qator qo'shib, uning ID raqamini qaytarish."""
    return get_db().insert_id(sql, args, commit=commit)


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
            (k, state_str, int(time.time())),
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
            (k, dumped, int(time.time())),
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
