"""
Lokal SQLite (freelancer_bot.db) ma'lumotlarini bulutli PostgreSQL (Neon / Supabase) bazaga
ko'chirish va tayyor SQL zaxira faylini (postgres_data_backup.sql) yaratish skripti.

Ishlatish usullari:
  1) SQL fayl ko'rinishida eksport qilish (Neon/Supabase SQL Editor'ga joylash uchun):
       python migrate_db.py --export-sql

  2) To'g'ridan-to'g'ri DATABASE_URL orqali bulutli PostgreSQL bazaga yuklash (.env ga DATABASE_URL yozgach):
       python migrate_db.py
"""

import os
import sqlite3
import sys
from pathlib import Path

import main as app

BASE_DIR = Path(__file__).resolve().parent
SQLITE_FILE = BASE_DIR / "freelancer_bot.db"
SQL_DUMP_FILE = BASE_DIR / "postgres_data_backup.sql"

TABLES_SPEC: list[tuple[str, list[str], str]] = [
    ("settings", ["key", "value"], "key"),
    (
        "users",
        [
            "id",
            "tg_id",
            "full_name",
            "username",
            "balance",
            "is_freelancer",
            "skills",
            "bio",
            "is_admin",
            "is_blocked",
            "frozen_until",
            "freeze_count",
            "rating_sum",
            "rating_count",
            "completed_orders",
            "trust_points",
            "created_at",
        ],
        "id",
    ),
    ("pending_admins", ["username"], "username"),
    (
        "orders",
        [
            "id",
            "client_id",
            "freelancer_id",
            "title",
            "description",
            "attachment_file_id",
            "attachment_type",
            "deadline",
            "price",
            "escrow_paid",
            "status",
            "channel_msg_id",
            "rating",
            "review_text",
            "created_at",
            "taken_at",
            "delivered_at",
            "completed_at",
        ],
        "id",
    ),
    ("deliveries", ["id", "order_id", "chat_id", "message_id", "created_at"], "id"),
    (
        "order_messages",
        ["id", "order_id", "sender_id", "sender_role", "chat_id", "message_id", "created_at"],
        "id",
    ),
    (
        "topups",
        [
            "id",
            "user_id",
            "amount",
            "receipt_file_id",
            "receipt_type",
            "status",
            "processed_by",
            "created_at",
            "processed_at",
        ],
        "id",
    ),
    (
        "withdrawals",
        [
            "id",
            "user_id",
            "amount",
            "card_info",
            "status",
            "processed_by",
            "created_at",
            "processed_at",
        ],
        "id",
    ),
    (
        "transactions",
        ["id", "user_id", "amount", "tx_type", "order_id", "note", "created_at"],
        "id",
    ),
]

SERIAL_TABLES = (
    "users",
    "orders",
    "deliveries",
    "order_messages",
    "topups",
    "withdrawals",
    "transactions",
)


def _sql_literal(val) -> str:
    if val is None:
        return "NULL"
    if isinstance(val, bool):
        return "1" if val else "0"
    if isinstance(val, (int, float)):
        return str(val)
    escaped = str(val).replace("'", "''")
    return f"'{escaped}'"


def export_postgres_sql(sqlite_path: Path = SQLITE_FILE, out_path: Path = SQL_DUMP_FILE) -> dict[str, int]:
    """Lokal SQLite bazadagi barcha jadvallar va ma'lumotlarni PostgreSQL SQL fayliga o'giradi."""
    if not sqlite_path.exists():
        raise FileNotFoundError(f"SQLite baza topilmadi: {sqlite_path}")

    src = sqlite3.connect(sqlite_path)
    src.row_factory = sqlite3.Row

    lines: list[str] = [
        "-- Avtomatik yaratilgan PostgreSQL ma'lumotlar zaxirasi (freelancer_bot.db dan)",
        "-- Ushbu faylni Neon.tech yoki Supabase SQL Editor oynasiga nusxalab Run qilishingiz mumkin.",
        "BEGIN;",
        app.SCHEMA_POSTGRES_SQL.strip(),
        "",
    ]

    counts: dict[str, int] = {}
    existing_tables = {
        r["name"] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }

    for table, cols, pk in TABLES_SPEC:
        if table not in existing_tables:
            counts[table] = 0
            continue
        table_cols = {r["name"] for r in src.execute(f"PRAGMA table_info({table})").fetchall()}
        select_exprs = [c if c in table_cols else f"'' AS {c}" for c in cols]
        rows = src.execute(f"SELECT {', '.join(select_exprs)} FROM {table}").fetchall()
        counts[table] = len(rows)
        if not rows:
            continue

        lines.append(f"-- {table} ({len(rows)} ta yozuv)")
        col_list = ", ".join(cols)
        update_cols = [c for c in cols if c != pk]
        conflict_clause = (
            f"ON CONFLICT ({pk}) DO UPDATE SET "
            + ", ".join(f"{c}=EXCLUDED.{c}" for c in update_cols)
            if update_cols
            else f"ON CONFLICT ({pk}) DO NOTHING"
        )
        for r in rows:
            vals = ", ".join(_sql_literal(r[c]) for c in cols)
            lines.append(f"INSERT INTO {table} ({col_list}) VALUES ({vals}) {conflict_clause};")
        lines.append("")

    lines.append("-- SERIAL ID ketma-ketliklarini yangilash")
    for tbl in SERIAL_TABLES:
        lines.append(
            f"SELECT setval(pg_get_serial_sequence('{tbl}', 'id'), "
            f"COALESCE((SELECT MAX(id) FROM {tbl}), 1), (SELECT COUNT(*) > 0 FROM {tbl}));"
        )
    lines.append("COMMIT;")
    lines.append("")

    src.close()
    out_path.write_text("\n".join(lines), encoding="utf-8")
    return counts


def migrate_to_remote_postgres(database_url: str, sqlite_path: Path = SQLITE_FILE) -> dict[str, int]:
    """Lokal SQLite bazadagi barcha ma'lumotlarni to'g'ridan-to'g'ri bulutli PostgreSQL bazaga yuklaydi."""
    if database_url.startswith("postgres://"):
        database_url = "postgresql://" + database_url[len("postgres://") :]

    pg = app.DatabaseAdapter(database_url=database_url)
    pg.executescript(app.SCHEMA_POSTGRES_SQL)

    src = sqlite3.connect(sqlite_path)
    src.row_factory = sqlite3.Row
    existing_tables = {
        r["name"] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }

    counts: dict[str, int] = {}
    pg.execute("BEGIN")
    try:
        for table, cols, pk in TABLES_SPEC:
            if table not in existing_tables:
                counts[table] = 0
                continue
            table_cols = {r["name"] for r in src.execute(f"PRAGMA table_info({table})").fetchall()}
            select_exprs = [c if c in table_cols else f"'' AS {c}" for c in cols]
            rows = src.execute(f"SELECT {', '.join(select_exprs)} FROM {table}").fetchall()
            counts[table] = len(rows)
            if not rows:
                continue

            col_list = ", ".join(cols)
            placeholders = ", ".join(["?"] * len(cols))
            update_cols = [c for c in cols if c != pk]
            conflict_clause = (
                f"ON CONFLICT ({pk}) DO UPDATE SET "
                + ", ".join(f"{c}=EXCLUDED.{c}" for c in update_cols)
                if update_cols
                else f"ON CONFLICT ({pk}) DO NOTHING"
            )
            sql = f"INSERT INTO {table} ({col_list}) VALUES ({placeholders}) {conflict_clause}"
            for r in rows:
                pg.execute(sql, tuple(r[c] for c in cols))

        for tbl in SERIAL_TABLES:
            pg.execute(
                f"SELECT setval(pg_get_serial_sequence('{tbl}', 'id'), "
                f"COALESCE((SELECT MAX(id) FROM {tbl}), 1), (SELECT COUNT(*) > 0 FROM {tbl}))"
            )
        pg.commit()
    except Exception:
        pg.rollback()
        raise
    finally:
        src.close()
        pg.close()

    return counts


def main() -> None:
    counts = export_postgres_sql()
    print(f"[OK] PostgreSQL zaxira fayli tayyorlandi: {SQL_DUMP_FILE.name}")
    for k, v in counts.items():
        print(f"   - {k}: {v} ta qator")

    if "--export-sql" in sys.argv:
        return

    db_url = os.getenv("DATABASE_URL", "").strip()
    if not db_url:
        print(
            "\n[ESLATMA] .env ichida DATABASE_URL hali kiritilmagan.\n"
            "Bulutli bazani (Neon.tech / Supabase) ochganingizdan so'ng:\n"
            "  A) postgres_data_backup.sql faylini Neon SQL Editor'ga nusxalab Run qiling, YOKI\n"
            "  B) .env ichiga DATABASE_URL=... yozib, `python migrate_db.py` buyrug'ini ishga tushiring."
        )
        return

    print("\nBulutli PostgreSQL bazaga ko'chirilmoqda...")
    remote_counts = migrate_to_remote_postgres(db_url)
    print("[OK] Barcha ma'lumotlar bulutli PostgreSQL bazaga muvaffaqiyatli ko'chirildi!")
    for k, v in remote_counts.items():
        print(f"   - {k}: {v} ta qator")


if __name__ == "__main__":
    main()
