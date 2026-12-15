"""
SQLite va PostgreSQL ma'lumotlar bazasi jadvallari sxemasi hamda boshlang'ich sozlamalar.
"""

from config.settings import DEFAULT_CHANNEL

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
