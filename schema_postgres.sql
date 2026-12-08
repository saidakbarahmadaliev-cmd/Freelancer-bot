-- =====================================================================
-- FREELANCER TELEGRAM BOT — POSTGRESQL SXEMASI (Neon.tech / Supabase)
-- Eslatma: main.py ishga tushganda bu jadvallarni avtomatik o'zi ham yaratadi.
-- =====================================================================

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

INSERT INTO pending_admins (username) VALUES ('tradecoder_997')
ON CONFLICT (username) DO NOTHING;
