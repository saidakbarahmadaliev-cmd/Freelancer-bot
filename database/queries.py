"""
Foydalanuvchilar, buyurtmalar, escrow to'lovlar, hamyon to'ldirish/yechish va jazo-reyting
bo'yicha barcha atomik baza amallari.
"""

from typing import Any, Optional

from config.settings import SUPER_ADMIN_USERNAMES, log
from database.connection import (
    DB_INTEGRITY_ERRORS,
    db_exec,
    db_one,
    get_db,
    get_int_setting,
    money_lock,
)
from utils.helpers import calc_commission, get_freelancer_level, now_ts


def ensure_user(tg_user) -> Any:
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


def user_by_id(uid: int) -> Optional[Any]:
    """Ichki ID bo'yicha foydalanuvchini topish."""
    return db_one("SELECT * FROM users WHERE id=?", (uid,))


def find_user_by_query(query: str) -> Optional[Any]:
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


# --- Elektron pul tranzaksiyalari (xavfsiz va atomik) ---

def _record_tx_no_commit(
    user_id: Optional[int],
    amount: int,
    tx_type: str,
    order_id: Optional[int] = None,
    note: str = "",
) -> None:
    """Ichki funksiya: balansni o'zgartiradi va jurnalga yozadi (tranzaksiya ichida)."""
    conn = get_db()
    if user_id is not None:
        conn.execute(
            "UPDATE users SET balance = balance + ? WHERE id=?",
            (amount, user_id),
        )
    conn.execute(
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
    conn = get_db()
    async with money_lock:
        try:
            conn.execute("BEGIN IMMEDIATE")
            client = db_one("SELECT balance FROM users WHERE id=?", (client_id,))
            if not client:
                conn.rollback()
                return None, False, "Foydalanuvchi topilmadi."

            can_pay_now = client["balance"] >= price
            escrow_flag = 1 if can_pay_now else 0

            order_id = conn.insert_id(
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

            conn.commit()
            return order_id, can_pay_now, None
        except Exception as e:
            conn.rollback()
            log.exception("create_order_with_escrow xatosi: %s", e)
            return None, False, "Xatolik yuz berdi, qayta urinib ko'ring."


async def lock_escrow_for_order(order_id: int, client_id: int) -> tuple[bool, str]:
    """Balanssiz ochilgan buyurtma uchun keyinchalik mijoz balansidan pulni escrow'ga band qilish."""
    conn = get_db()
    async with money_lock:
        try:
            conn.execute("BEGIN IMMEDIATE")
            order = db_one("SELECT * FROM orders WHERE id=? AND client_id=?", (order_id, client_id))
            if not order or order["status"] in ("completed", "cancelled"):
                conn.rollback()
                return False, "Buyurtma topilmadi yoki allaqachon yakunlangan."
            if order["escrow_paid"]:
                conn.rollback()
                return False, "Bu buyurtma to'lovi allaqachon band qilingan."
            _record_tx_no_commit(
                client_id,
                -order["price"],
                "escrow_hold",
                order_id,
                f"Buyurtma #{order_id} uchun to'lov band qilindi",
            )
            conn.execute("UPDATE orders SET escrow_paid=1 WHERE id=?", (order_id,))
            conn.commit()
            return True, ""
        except DB_INTEGRITY_ERRORS:
            conn.rollback()
            return False, "Elektron balansingizda mablag' yetarli emas! Avval hamyonni to'ldiring."
        except Exception as e:
            conn.rollback()
            return False, str(e)


async def cancel_order_and_refund(order_id: int, allowed_statuses: tuple = ("open",)) -> tuple[bool, bool]:
    """
    Buyurtmani bekor qiladi. Faqat escrow_paid=1 bo'lgan buyurtmalardagina pul mijoz balansiga qaytariladi!
    Natija: (bekor_qilindimi, pul_qaytarildimi).
    """
    conn = get_db()
    async with money_lock:
        try:
            conn.execute("BEGIN IMMEDIATE")
            marks = ",".join("?" * len(allowed_statuses))
            order = db_one("SELECT * FROM orders WHERE id=?", (order_id,))
            if not order:
                conn.rollback()
                return False, False
            cur = conn.execute(
                f"UPDATE orders SET status='cancelled' WHERE id=? AND status IN ({marks})",
                (order_id, *allowed_statuses),
            )
            if cur.rowcount == 0:
                conn.rollback()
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

            conn.commit()
            return True, refunded
        except Exception:
            conn.rollback()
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
    conn = get_db()
    async with money_lock:
        try:
            conn.execute("BEGIN IMMEDIATE")
            marks = ",".join("?" * len(allowed_statuses))
            order = db_one("SELECT * FROM orders WHERE id=?", (order_id,))
            if not order or not order["freelancer_id"]:
                conn.rollback()
                return "invalid", None

            if not order["escrow_paid"]:
                client = db_one("SELECT balance FROM users WHERE id=?", (order["client_id"],))
                if not client or client["balance"] < order["price"]:
                    conn.rollback()
                    return "no_balance", None
                _record_tx_no_commit(
                    order["client_id"],
                    -order["price"],
                    "escrow_hold",
                    order_id,
                    f"Buyurtma #{order_id} yakunida mijoz balansidan yechildi",
                )
                conn.execute("UPDATE orders SET escrow_paid=1 WHERE id=?", (order_id,))

            cur = conn.execute(
                f"UPDATE orders SET status='completed', completed_at=? WHERE id=? AND status IN ({marks})",
                (now_ts(), order_id, *allowed_statuses),
            )
            if cur.rowcount == 0:
                conn.rollback()
                return "invalid", None

            fee, net = calc_commission(order["price"])
            fid = order["freelancer_id"]

            _record_tx_no_commit(
                fid,
                net,
                "order_payout",
                order_id,
                f"Buyurtma #{order_id} uchun to'lov",
            )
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

            conn.execute(
                "UPDATE users SET completed_orders = completed_orders + 1 WHERE id=?",
                (fid,),
            )

            was_frozen = False
            pts_delta = 0
            if rating is not None:
                was_frozen, pts_delta = _apply_rating_and_penalty_no_commit(
                    order_id, fid, rating, review_text, base_already_added=False
                )
            else:
                pts_delta = 5
                conn.execute(
                    "UPDATE users SET trust_points = trust_points + ? WHERE id=?",
                    (pts_delta, fid),
                )

            fl_after = db_one("SELECT trust_points FROM users WHERE id=?", (fid,))
            new_lvl = get_freelancer_level(fl_after["trust_points"] if fl_after else 0)[0]

            conn.commit()
            return "ok", (net, fee, was_frozen, pts_delta, old_lvl, new_lvl)
        except Exception:
            conn.rollback()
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
    conn = get_db()
    conn.execute(
        "UPDATE orders SET rating=?, review_text=? WHERE id=?",
        (stars, review_text, order_id),
    )
    conn.execute(
        "UPDATE users SET rating_sum = rating_sum + ?, rating_count = rating_count + 1 WHERE id=?",
        (stars, freelancer_id),
    )
    low_max = get_int_setting("low_rating_max")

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
    conn.execute("UPDATE users SET trust_points=? WHERE id=?", (updated_pts, freelancer_id))

    if stars <= low_max:
        freeze_days = get_int_setting("freeze_days")
        base_time = max(
            now_ts(),
            db_one("SELECT frozen_until FROM users WHERE id=?", (freelancer_id,))["frozen_until"],
        )
        freeze_until = base_time + freeze_days * 86400
        conn.execute(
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
    conn = get_db()
    async with money_lock:
        try:
            conn.execute("BEGIN IMMEDIATE")
            order = db_one("SELECT * FROM orders WHERE id=?", (order_id,))
            if not order or order["status"] != "completed" or order["rating"] is not None:
                conn.rollback()
                return None
            fid = order["freelancer_id"]
            old_pts = db_one("SELECT trust_points FROM users WHERE id=?", (fid,))["trust_points"]
            old_lvl = get_freelancer_level(old_pts)[0]

            was_frozen, pts_delta = _apply_rating_and_penalty_no_commit(
                order_id, fid, stars, review_text, base_already_added=True
            )
            new_pts = db_one("SELECT trust_points FROM users WHERE id=?", (fid,))["trust_points"]
            new_lvl = get_freelancer_level(new_pts)[0]

            conn.commit()
            return was_frozen, pts_delta, old_lvl, new_lvl
        except Exception:
            conn.rollback()
            raise


async def approve_topup(topup_id: int, admin_id: int) -> Optional[Any]:
    """Admin to'ldirish chekini tasdiqlaganda mijoz elektron balansini oshiradi."""
    conn = get_db()
    async with money_lock:
        try:
            conn.execute("BEGIN IMMEDIATE")
            t = db_one("SELECT * FROM topups WHERE id=?", (topup_id,))
            if not t or t["status"] != "pending":
                conn.rollback()
                return None
            cur = conn.execute(
                "UPDATE topups SET status='approved', processed_by=?, processed_at=? WHERE id=? AND status='pending'",
                (admin_id, now_ts(), topup_id),
            )
            if cur.rowcount == 0:
                conn.rollback()
                return None
            _record_tx_no_commit(
                t["user_id"],
                t["amount"],
                "topup",
                None,
                f"Hisob to'ldirildi (so'rov #{topup_id})",
            )
            conn.commit()
            return t
        except Exception:
            conn.rollback()
            raise


async def create_withdraw_request(user_id: int, amount: int, card_info: str) -> Optional[int]:
    """Pul yechish so'rovi yaratilganda balansdan summani darhol band qiladi."""
    conn = get_db()
    async with money_lock:
        try:
            conn.execute("BEGIN IMMEDIATE")
            _record_tx_no_commit(
                user_id,
                -amount,
                "withdraw_hold",
                None,
                f"Kartaga yechish so'rovi ({card_info[:25]})",
            )
            wd_id = conn.insert_id(
                "INSERT INTO withdrawals (user_id, amount, card_info, status, created_at) "
                "VALUES (?, ?, ?, 'pending', ?)",
                (user_id, amount, card_info, now_ts()),
                commit=False,
            )
            conn.commit()
            return wd_id
        except DB_INTEGRITY_ERRORS:
            conn.rollback()
            return None
        except Exception:
            conn.rollback()
            raise


async def reject_withdraw_request(wd_id: int, admin_id: int) -> Optional[Any]:
    """Pul yechish so'rovi rad etilganda pulni foydalanuvchi balansiga qaytaradi."""
    conn = get_db()
    async with money_lock:
        try:
            conn.execute("BEGIN IMMEDIATE")
            w = db_one("SELECT * FROM withdrawals WHERE id=?", (wd_id,))
            if not w or w["status"] != "pending":
                conn.rollback()
                return None
            cur = conn.execute(
                "UPDATE withdrawals SET status='rejected', processed_by=?, processed_at=? WHERE id=? AND status='pending'",
                (admin_id, now_ts(), wd_id),
            )
            if cur.rowcount == 0:
                conn.rollback()
                return None
            _record_tx_no_commit(
                w["user_id"],
                w["amount"],
                "withdraw_refund",
                None,
                f"Yechish so'rovi #{wd_id} rad etildi — pul qaytarildi",
            )
            conn.commit()
            return w
        except Exception:
            conn.rollback()
            raise


async def admin_adjust_balance(user_id: int, delta: int, note: str) -> tuple[bool, str]:
    """Admin tomonidan foydalanuvchi elektron balansiga bevosita pul qo'shish yoki ayirish."""
    conn = get_db()
    async with money_lock:
        try:
            conn.execute("BEGIN IMMEDIATE")
            tx_type = "admin_add" if delta >= 0 else "admin_sub"
            _record_tx_no_commit(user_id, delta, tx_type, None, note)
            conn.commit()
            return True, ""
        except DB_INTEGRITY_ERRORS:
            conn.rollback()
            return False, "Foydalanuvchi balansi manfiy bo'lib qolishi mumkin emas!"
        except Exception as e:
            conn.rollback()
            return False, str(e)
