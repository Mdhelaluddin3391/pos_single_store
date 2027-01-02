# FinovaPOS Single-Store Retail POS SaaS (`pos_single_store/`)

Enterprise **Offline-First Single-Store Retail POS & Inventory SaaS** built for **Windows & Linux** desktop workstations + **Android Store Companion App**, powered by a dedicated **Django / DRF / PostgreSQL / Redis** subscription backend.

> **Product Scope (For Engineers):** FinovaPOS is strictly a **Single-Store In-Shop Retail POS & Back-Office Software** (no online delivery, no dark-store fulfillment, no rider fleet).

---

## Core Architecture

1. **`native_desktop/` — Pure Native PySide6 (Qt 6) Desktop POS (Windows & Linux)**
   - Packaged as single-file portable executables via PyInstaller (`.github/workflows/build-native-pos.yml`, `native_desktop/exidash_pos.spec`).
   - **12 Retail Modules:** POS Billing, Inventory & GRN, Products, Barcode Labels, Bills & Returns, Suppliers & POs, Customers & Pay Later, Offers & Loyalty, Cash & Accounts (3-tier Drawer → Store Safe → Bank), Reports & CA/Tally/Excel Hub (including Stock Ownership & Pay Later Credit Statements), Team & Roles, and Settings.
   - **Offline-First Engine:** Local SQLite catalog (<1 ms barcode lookup) + queued offline bills with HMAC-signed 72-hour offline subscription leases.
   - **Universal Hardware:** Driverless USB/LAN/Serial/Bluetooth + OS Spooler ESC/POS, Raster, StarPRNT, TSPL2, ZPL (203/300 DPI), EPL2, CPCL, cash drawer kick, 2nd-screen Customer Display + VFD Pole Display, and full Touchscreen Keyboard.

2. **`hardware_bridge/` — Shared Hardware & Offline Storage Library**
   - Thermal receipt builder, barcode/jewellery/pharmacy/apparel hang-tag generators, multi-transport printer discovery, VFD pole display driver, and SQLite offline queue.

3. **`store_app/` — Expo React Native Android Store Companion App**
   - Pairs wirelessly with any billing counter (`Counter 1`..`Counter 5`) via QR / OTP.
   - Live wireless barcode scanner, Dynamic UPI QR customer payment display, GRN stock receiving, stock audit, pricing updates, and customer returns.

4. **`backend/` — Subscription SaaS API (Django / DRF / Daphne ASGI / Celery / PostgreSQL 16 / Redis 7)**
   - **Subscription & Seat Licensing (`saas/`):** Fail-closed subscription enforcement (`402 SUBSCRIPTION_LOCKED`), plan `max_counters` (default 5 workstations per store), and `max_staff` enforcement.
   - **Workstation Activation & Strict Device-Seat Auth (`orders/views/terminals.py`, `users/views.py`):**
     - One-time 6-digit **PC Activation Codes** (10-minute single-use Redis codes) let Store Admins activate Counter 2..5 PCs without sharing Admin passwords.
     - Staff accounts can only sign in on Admin-activated store workstations; 6th unauthorized PCs are blocked (`COUNTER_LIMIT_REACHED` / `PC_NOT_ACTIVATED`).
     - Redis-backed instant JWT revocation (`RevocationAwareJWTAuthentication`) powers Force-Logout, Suspend, and Password Reset across all counters and mobile devices.
   - **Clean Single-Store Retail Roles (8 Active Roles):**
     - `ADMIN` / `CEO` (Store Owner), `MANAGER`, `STORE_SUPERVISOR`, `CASHIER`, `EMPLOYEE` (Store Associate), `INVENTORY_MANAGER`, `CATALOG_MANAGER`, `ACCOUNTANT`.
   - **Financial & Tax Compliance:** Atomic store-wide invoice numbering (`StoreInvoiceSequence`), discount-prorated GST/HSN/B2CS/Table 13 reporting, Stock Ownership Valuation (Store Direct + Distributor Purchased vs Consignment Partner), Pay Later Credit Reconciliation, Double-Entry GL, Tally Prime XML, and Multi-Sheet Excel CA Audit Packs.

---

## Note for Engineers: Legacy Schema Compatibility (Zero-Downtime DB)
- `backend/delivery/` remains in `INSTALLED_APPS` **solely** to preserve existing PostgreSQL foreign-key schema compatibility with zero migrations; **all delivery/rider HTTP and WebSocket endpoints are unmounted/disabled**.
- Legacy DB choice values (`PICKER_PACKER`, `RIDER`, `DARK_STORE`, `MEGA_STORE`) are retained only inside Django model choice tuples for zero-migration compatibility and are **strictly hidden/blocked** across all APIs, Desktop POS, and Store App flows.
- `android_app/` is a reserved legacy stub directory and is not part of the active build.
