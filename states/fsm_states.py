"""
Barcha jarayon bosqichlari uchun Aiogram FSM holatlari (StatesGroup).
"""

from aiogram.fsm.state import State, StatesGroup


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
