"""
Barcha bot bo'limlari handlerlarini asl tartibda (1..7) ro'yxatdan o'tkazuvchi paket.
"""

from handlers.routers import menu_router, router

# MUHIM: Import tartibi handlerlar ishlash ustuvorligini 100% asl holatda saqlaydi!
from handlers import common  # noqa: E402, F401
from handlers import wallet  # noqa: E402, F401
from handlers import client  # noqa: E402, F401
from handlers import freelancer  # noqa: E402, F401
from handlers import chat  # noqa: E402, F401
from handlers import rating  # noqa: E402, F401
from handlers import admin  # noqa: E402, F401

__all__ = [
    "admin",
    "chat",
    "client",
    "common",
    "freelancer",
    "menu_router",
    "rating",
    "router",
    "wallet",
]
