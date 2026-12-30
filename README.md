# ExiDash Single-Store Retail POS (`pos_single_store/`)

Independent **Single-Store Retail POS SaaS** project with its own **dedicated backend, UI, hardware bridge, Android apps, and 1 desktop installer**.

- **Plan active:** `OFFLINE_POS` only (Single-Location Retail POS — ₹499/mo · ₹4,999/yr, optional bin tracking, unlimited staff).
- **Local ports:** Web `http://localhost:5180` · API `http://localhost:8010`.

## Software Built
- **Windows:** `ExiDash-Store-POS-Setup.exe`
- **Linux:** `ExiDash-Store-POS.AppImage` / `.deb`
- **Android Business App:** `android_app/` (Pure Expo React Native, `com.exidash.pos`, Google Play Billing)
- **Android Floor App:** `store_app/` (GRN receiving, barcode scan, stock audit)

## Contents
- `backend/` — Dedicated Single-Store Django/DRF/Celery API
- `web_admin/` — Single-Store POS UI (`HqConsolePage` removed; bundled locally inside desktop installer)
- `desktop_app/` — Electron 33 builder (`npm run dist:win` / `npm run dist:linux`)
- `hardware_bridge/` — 58/80mm ESC/POS receipts + TSPL2/ZPL II/ESC-POS barcode labels + LAN TCP:9100 + cash drawer + offline SQLite queue
- `docker-compose.yml` & `nginx/` — Independent deployment stack
