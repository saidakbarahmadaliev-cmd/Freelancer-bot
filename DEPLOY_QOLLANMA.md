# Bepul 24/7 Serverga Joylash Qo'llanmasi (GitHub + Neon + Render + UptimeRobot)

## 1-qadam: Bepul PostgreSQL baza ochish (Neon.tech — 2 daqiqa)
1. https://neon.tech saytiga kiring (GitHub yoki Google orqali bepul, kartasiz ro'yxatdan o'ting).
2. **New Project** tugmasini bosing (masalan: `freelancer-bot`).
3. Ekranda chiqqan **Connection string** (`postgresql://...sslmode=require`) havolasini nusxalab oling — bu sizning `DATABASE_URL` manzilingiz.
4. **Mavjud ma'lumotlarni (foydalanuvchilar, balanslar, buyurtmalarni) ko'chirish:**
   - **Usul A (brauzerda):** Neon menyusidan **SQL Editor** ga kiring -> kompyuteringizdagi `postgres_data_backup.sql` fayli ichidagi kodni joylab **Run** tugmasini bosing.
   - **Usul B (terminalda):** Lokal `.env` faylidagi `DATABASE_URL=` qatoriga havolani yozib, `pipenv run python migrate_db.py` buyrug'ini ishga tushiring.
   - *(Agar bo'sh baza bilan boshlamoqchi bo'lsangiz, hech narsa qilmasangiz ham `main.py` barcha jadvallarni avtomatik o'zi yaratadi).*

## 2-qadam: Loyihani GitHub'ga joylash
`.gitignore` fayli `.env`, `freelancer_bot.db` va `postgres_data_backup.sql` kabi maxfiy fayllarni GitHub'ga chiqib ketishidan himoya qiladi.
GitHub'da yangi repository (masalan, **Private** qilib) ochib, loyihani push qiling.

## 3-qadam: Bepul Serverga ulash (Render.com — 2 daqiqa)
1. https://render.com saytiga GitHub orqali kiring (karta so'ramaydi).
2. **New +** -> **Web Service** ni tanlang va GitHub repository'ingizni ulang.
3. Sozlamalar:
   - **Runtime:** `Python 3`
   - **Build Command:** `pip install -r requirements.txt`
   - **Start Command:** `python main.py`
   - **Instance Type:** `Free` ($0/month)
4. **Environment Variables** bo'limiga 3 ta qiymat qo'shing:
   - `PYTHON_VERSION` = `3.12.8`
   - `BOT_TOKEN` = *(BotFather bergan tokeningiz — `.env` faylingizda turibdi)*
   - `DATABASE_URL` = *(1-qadamda Neon.tech dan olgan `postgresql://...` havola)*
5. **Deploy Web Service** tugmasini bosing. Bot ishga tushib, sizga `https://freelancer-telegram-bot-xxxx.onrender.com` ko'rinishida havola beradi.

## 4-qadam: 24/7 Uxlab qolmasligini yoqish (UptimeRobot — 1 daqiqa)
1. https://uptimerobot.com saytida bepul profil oching.
2. **+ Add New Monitor** -> **HTTP(s)** tanlang:
   - **Friendly Name:** `Freelancer Bot`
   - **URL:** `https://freelancer-telegram-bot-xxxx.onrender.com/health` *(Render bergan havola + `/health`)*
   - **Monitoring Interval:** `5 minutes`
3. **Create Monitor** bosing — bo'ldi! Bot endi **24/7 uzluksiz** ishlaydi.

## Keyinchalik botga o'zgartirish kiritish
Kompyuteringizda `main.py` ni o'zgartirib:
```powershell
git add .
git commit -m "Yangilanish"
git push
```
qilsangiz, Render o'zgarishni avtomatik tortib olib, 1 daqiqada botni yangilaydi (ma'lumotlar bazasi esa Neon'da xavfsiz saqlanib qolaveradi).
