# Loyiha Tuzilishi va Papkalar Bo'yicha Qo'llanma (`help.md`)

Ushbu hujjat **Freelancer Xizmati Telegram Boti** kodlarining qaysi papka va faylda joylashganini hamda keyinchalik o'zgartirish kiritmoqchi bo'lganingizda aynan qayerga kirish kerakligini tushuntiradi.

---

## 1. Umumiy Papkalar Xaritasi

```text
Freelancer loyiha/
│
├── main.py                  # Asosiy ishga tushirish fayli (Render va lokal kompyuter uchun)
├── help.md                  # Shu qo'llanma (qaysi papka nima vazifa bajarishi)
├── DEPLOY_QOLLANMA.md       # Serverga (GitHub + Neon + Render + UptimeRobot) joylash yo'riqnomasi
├── migrate_db.py            # Lokal SQLite bazani bulutli PostgreSQL bazaga ko'chirish skripti
├── schema_postgres.sql      # PostgreSQL jadvallari sxemasi
├── requirements.txt         # Serverga o'rnatiladigan Python kutubxonalar ro'yxati
├── render.yaml / Procfile   # Render serveri uchun ishga tushirish sozlamalari
│
├── config/                  # 1. SOZLAMALAR VA KONFIGURATSIYA
│   ├── __init__.py
│   └── settings.py          # .env o'qish, BOT_TOKEN, DATABASE_URL, kanal, super-admin, limitlar
│
├── database/                # 2. MA'LUMOTLAR BAZASI VA PUL TRANZAKSIYALARI
│   ├── __init__.py
│   ├── schemas.py           # SQLite va PostgreSQL jadval sxemalari + standart sozlamalar
│   ├── connection.py        # Ikki rejimli baza ulanishi (DatabaseAdapter) va FSM saqlovchi
│   └── queries.py           # Escrow, balans, to'ldirish, pul yechish, reyting va jazo hisob-kitoblari
│
├── keyboards/               # 3. TUGMALAR VA KLAVIATURALAR
│   ├── __init__.py
│   └── buttons.py           # Asosiy menyu, muddat, tasdiqlash, baholash va admin panel tugmalari
│
├── states/                  # 4. JARAYON BOSQICHLARI (FSM HOLATLARI)
│   ├── __init__.py
│   └── fsm_states.py        # Buyurtma berish, hamyon, freelancer ro'yxatdan o'tish va admin bosqichlari
│
├── handlers/                # 5. BOT BO'LIMLARI (FOYDALANUVCHI VA ADMIN EKRANLARI)
│   ├── __init__.py          # Barcha bo'limlarni tartib bilan ulovchi modul
│   ├── routers.py           # menu_router va router obyektlari
│   ├── common.py            # /start, deep-link, /cancel hamda «Qoidalar va Yordam» bo'limi
│   ├── wallet.py            # «Elektron hamyon»: balans, chek yuborib to'ldirish, pul yechish, tarix
│   ├── client.py            # «Buyurtma berish», kanalga e'lon chiqarish va «Buyurtmalarim»
│   ├── freelancer.py        # «Freelancer bo'limi»: ro'yxatdan o'tish, Top-10, ish olish va topshirish
│   ├── chat.py              # Mijoz va Freelancer o'rtasidagi anonim bot yozishmalari
│   ├── rating.py            # 1..5 yulduz baholash va past baho uchun 3 kunlik muzlatish jazosi
│   └── admin.py             # «Admin panel»: statistika, cheklar, foydalanuvchilar, sozlamalar, broadcast
│
├── services/                # 6. ORQA FON VAZIFALARI VA 24/7 SERVER XIZMATLARI
│   ├── __init__.py
│   └── background.py        # 72 soatda avto-qabul qilish, 24/7 /health web-port va lokal yagona nusxa qulfi
│
└── utils/                   # 7. YORDAMCHI FUNKSIYALAR
    ├── __init__.py
    └── helpers.py           # Pul/vaqt formatlash, HTML tozalash, 1..5 freelancer darajalari, komissiya
```

---

## 2. Har Bir Papkaning Batafsil Vazifasi

### 📁 `config/` — Asosiy sozlamalar
- **`config/settings.py`**:
  - `.env` yoki Render `Environment Variables` ichidan `BOT_TOKEN` va `DATABASE_URL` ni o'qiydi.
  - Standart kanal (`@freelancer_vakansiya`), doimiy Super Admin (`SUPER_ADMIN_USERNAMES = {"tradecoder_997"}`), bitta freelancer olishi mumkin bo'lgan maksimal faol ishlar soni (`MAX_ACTIVE_ORDERS_PER_FREELANCER = 3`) va avto-qabul vaqti (`AUTO_COMPLETE_HOURS = 72`) shu yerda turadi.

### 📁 `database/` — Ma'lumotlar bazasi va moliya mantiqi
- **`database/schemas.py`**: Barcha 10 ta jadval (`settings`, `users`, `pending_admins`, `orders`, `deliveries`, `order_messages`, `topups`, `withdrawals`, `transactions`, `fsm_states`) va boshlang'ich `DEFAULT_SETTINGS` qiymatlari.
- **`database/connection.py`**:
  - `DatabaseAdapter`: Serverda **PostgreSQL (Neon/Supabase)**, lokal kompyuterda esa **SQLite (`freelancer_bot.db`)** bilan avtomatik ishlaydi va uzilishlarda qayta ulanadi.
  - `db_one`, `db_all`, `db_exec`, `db_insert_id`, `get_setting`, `set_setting` hamda qadamlarni bazada saqlovchi `DatabaseFSMStorage`.
- **`database/queries.py`**:
  - Barcha atomik pul operatsiyalari (`money_lock` qulfi bilan): buyurtma yaratish va escrow band qilish (`create_order_with_escrow`), bekor qilish va pul qaytarish (`cancel_order_and_refund`), ishni yakunlab komissiya ushlash va freelancerga o'tkazish (`complete_order_and_payout`), chekni tasdiqlash (`approve_topup`), pul yechish (`create_withdraw_request`) hamda reyting/muzlatish ballarini hisoblash.

### 📁 `keyboards/` — Tugmalar va menyular
- **`keyboards/buttons.py`**:
  - Asosiy menyudagi barcha tugma nomlari (`BTN_NEW_ORDER`, `BTN_MY_ORDERS`, `BTN_WALLET`, `BTN_FREELANCER`, `BTN_RULES`, `BTN_ADMIN_PANEL`, `BTN_CANCEL`).
  - Buyurtma holati matnlari (`ORDER_STATUS_TEXT`) va barcha klaviatura funksiyalari (`main_menu_kb`, `cancel_kb`, `deadline_kb`, `order_confirm_kb`, `rating_keyboard`, `admin_panel_kb`, `ikb`).

### 📁 `states/` — Bosqichma-bosqich kiritish holatlari (FSM)
- **`states/fsm_states.py`**:
  - Foydalanuvchi ketma-ket ma'lumot kiritadigan barcha jarayonlar bosqichlari (`NewOrderState`, `TopUpState`, `WithdrawState`, `FreelancerRegState`, `DeliverWorkState`, `RevisionRequestState`, `ChatRelayState`, `AdminActionState`).

### 📁 `handlers/` — Botning barcha bo'limlari va tugma javoblari
- **`handlers/common.py`**: `/start` salomlashuv matni, kanaldan «Buyurtmani olish» bosilganda ochiladigan deep-link, `❌ Bekor qilish` va `ℹ️ Qoidalar va Yordam` matni.
- **`handlers/wallet.py`**: `💰 Elektron hamyon` oynasi, balansni to'ldirish (summa -> karta raqami -> skrinshot chekni adminga yuborish), pul yechish so'rovi va oxirgi 15 ta operatsiya tarixi.
- **`handlers/client.py`**: `📝 Buyurtma berish` (sarlavha -> matn/rasm/TZ fayl tavsifi -> muddat -> narx -> tasdiqlash), vakansiyalar kanaliga chiqadigan e'lon ko'rinishi (`format_channel_post`), `📦 Buyurtmalarim` va buyurtma kartasi (`send_order_card`).
- **`handlers/freelancer.py`**: `👨‍💻 Freelancer bo'limi`, ro'yxatdan o'tish va profilni tahrirlash, Top-10 freelancerlar jadvali, buyurtmani olish (`ord:take`), tayyor ishni yuklash (`DeliverWorkState`) va mijozning qayta ishlashga qaytarish so'rovi (`RevisionRequestState`).
- **`handlers/chat.py`**: Mijoz va freelancer shaxsiy profilini ochmasdan bot orqali yozishishi (`chat:write`).
- **`handlers/rating.py`**: Ish yakunida 1..5 yulduz baholash va 1–2 yulduz qo'yilganda freelancerni 3 kunga muzlatish xabarnomalari.
- **`handlers/admin.py`**: `🔐 Admin panel` (/admin), to'liq moliyaviy statistika, cheklarni tasdiqlash/rad etish, pul yechishlarni belgilash, foydalanuvchi qidirish va balansini o'zgartirish/muzlatish/bloklash, buyurtmalarni majburiy bekor qilish yoki to'lash, karta va komissiya sozlamalari, yangi admin qo'shish va barchaga e'lon yuborish (`broadcast`).

### 📁 `services/` — Orqa fon va server xizmatlari
- **`services/background.py`**:
  - Topshirilgan ishga mijoz 72 soat javob bermasa avto-qabul qiluvchi fon jarayoni (`auto_complete_delivered_orders`).
  - Render va UptimeRobot 24/7 ishlashi uchun `/` va `/health` HTTP porti (`start_health_web_server`).
  - Lokal kompyuterda 2 ta bot nusxasi to'qnashmasligi uchun himoya (`ensure_single_instance`).

### 📁 `utils/` — Yordamchi funksiyalar
- **`utils/helpers.py`**:
  - Pul (`150 000 so'm`), sana-vaqt, qolgan muzlatish vaqti formatlash.
  - Freelancer ishonchlilik darajalari ro'yxati (`FREELANCER_LEVELS`: 1-darajadan 5-darajagacha kerakli ballar va unvon nomlari).

---

## 3. Tezkor Jadval: «Nimani o'zgartirish uchun qayerga kiraman?»

| Qilmoqchi bo'lgan o'zgarishingiz | Qaysi faylni ochasiz? |
| :--- | :--- |
| `/start` salomlashuv matni yoki «Qoidalar va Yordam» matnini o'zgartirish | `handlers/common.py` |
| Menyu tugmalari yozuvini yoki smayliklarini o'zgartirish | `keyboards/buttons.py` |
| Buyurtma berish qadamlari yoki kanalga chiqadigan e'lon ko'rinishini o'zgartirish | `handlers/client.py` |
| Freelancer kabineti, buyurtma olish yoki tayyor ish yuklash matnlarini o'zgartirish | `handlers/freelancer.py` |
| Freelancer darajalari nomini yoki kerakli ballarni (0, 30, 80, 180, 350) o'zgartirish | `utils/helpers.py` |
| Hamyon, chek yuborish yoki pul yechish matnlarini o'zgartirish | `handlers/wallet.py` |
| Baholash va 3 kunlik jazo matnlarini o'zgartirish | `handlers/rating.py` |
| Pul hisob-kitobi, komissiya va reyting ballari formulasini o'zgartirish | `database/queries.py` |
| Admin panel tugmalari va boshqaruv amallarini o'zgartirish | `handlers/admin.py` va `keyboards/buttons.py` |
| Maksimal faol buyurtmalar soni (3 ta) yoki avto-qabul soatini (72 soat) o'zgartirish | `config/settings.py` |

---

## 4. O'zgartirish Kiritgandan Keyin Serverni Yangilash

Istalgan papkadagi faylni o'zgartirib bo'lgach, terminalda quyidagi 3 qator buyruqni bersangiz bas:

```powershell
git add .
git commit -m "O'zgarish tavsifi"
git push
```

**Render** serveri GitHub'dagi yangilanishni avtomatik ko'radi va ~1 daqiqa ichida botni yangi kod bilan ishga tushiradi (ma'lumotlar bazasi esa **Neon PostgreSQL** da xavfsiz saqlanib qoladi).
