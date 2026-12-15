"""
Umumiy Aiogram router obyektlari:
- menu_router: asosiy menyu buyruqlari uchun (FSM holatlaridan ustun turadi)
- router: barcha FSM bosqichlari va inline tugmalar (callback) uchun
"""

from aiogram import Router

menu_router = Router()
router = Router()
