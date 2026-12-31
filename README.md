# ExiDash Single-Store Retail POS (`pos_single_store/`)

Enterprise **Single-Store Retail POS SaaS** with **Multi-Counter Billing (up to 5 billing PCs per store)**, native **Windows & Linux** desktop software, **Android Store Companion App**, and a dedicated Django/DRF/PostgreSQL/Redis backend.

- **Plan active:** `OFFLINE_POS` (Single-Location Retail POS — ₹499/mo · ₹4,999/yr, **up to 5 billing counters**, optional bin tracking, unlimited staff with RBAC).
- **Local API port:** `http://localhost:8010` (Nginx → Django/Daphne).

## Components
- `backend/` — Dedicated Single-Store Django/DRF/Celery API:
  - Fail-closed subscription enforcement (`402 SUBSCRIPTION_LOCKED`) & HMAC-signed 72-hour offline lease tokens
  - Atomic store-wide GST invoice sequence (`StoreInvoiceSequence` with row-level `select_for_update`)
  - Up to 5 simultaneous billing counters (`PosTerminal` device binding, heartbeat, per-counter shifts & cash drawers)
  - Role-based access control (Admin, Manager, Supervisor, Cashier, Inventory Manager, Accountant, Employee)
- `native_desktop/` — Pure Native **PySide6 (Qt 6)** Desktop POS for **Windows & Linux** (packaged via PyInstaller):
  - Multi-Counter Manager (`Counter 1`..`Counter 5` PC binding & live counter dashboard)
  - USB/HID barcode scanner guns, 58mm/80mm thermal printers (Windows spooler, Linux CUPS, LAN TCP:9100), TSPL2/ZPL/ESC-POS barcode labels, cash drawer pulse, customer display
  - SQLite offline catalog & bill queue with signed offline lease verification
- `hardware_bridge/` — Shared ESC/POS receipt builder, TSPL2/ZPL/ESC-POS barcode & apparel hang-tag generator, and local SQLite offline queue
- `store_app/` — Expo React Native **Android Store Companion App** (wireless mobile barcode scanner paired to any counter, dynamic counter UPI QR pay display, GRN receiving, stock audit, pricing, returns)
- `android_app/` — Reserved placeholder stub (retained for future cleanup)
- `docker-compose.yml` & `nginx/` — Production Docker stack (PostgreSQL 16, Redis 7, Django/Daphne, Celery Worker & Beat, Nginx)
