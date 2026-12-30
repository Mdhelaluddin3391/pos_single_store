# ExiDash Store POS — Pure Native Qt 6 Desktop Software

Zero HTML · Zero Browser · Zero Chromium. Built with **Python + Qt 6 (`PySide6`)** and compiled to standalone **Windows `.exe`** and **Linux** binaries via PyInstaller.

## Run Locally (Linux / Windows)
```bash
cd pos_single_store/native_desktop
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python main.py
```

## Build Standalone Executable
- **Linux:** `./build_linux.sh` → `dist/ExiDash-Store-POS/ExiDash-Store-POS`
- **Windows:** `build_windows.bat` → `dist\ExiDash-Store-POS\ExiDash-Store-POS.exe`
- **GitHub Actions (Automated Windows + Linux):** Trigger `.github/workflows/build-native-pos.yml` or push tag `native-v*`.

## Integrated Modules (No Browser Required)
- **App Launcher (`Ctrl+1`)** — Live KPIs & quick launch tiles with **Pop Out Window ↗**
- **Point of Sale (`Ctrl+2`)** — Barcode scan, loose weight qty, discount guard, Cash/UPI/Card/Split/Pay Later, Hold/Resume, direct ESC/POS print, cash drawer kick, **SQLite offline billing queue + auto-sync**
- **Inventory & Stock (`Ctrl+3`)** — Stock levels, low/out-of-stock filter, adjustments & movements
- **Products & Items (`Ctrl+4`)** — Add/edit items, MRP, selling price, cost, GST, HSN & loose flag
- **Barcodes & Labels (`Ctrl+5`)** — Direct **TSPL2 / ZPL II / ESC-POS** thermal sticker printing (USB & LAN TCP:9100)
- **Bills & Returns (`Ctrl+6`)** — Sales history, receipt preview/reprint & returns
- **Suppliers & POs (`Ctrl+7`)** — Vendors CRUD & purchase orders
- **Customers & Khata (`Ctrl+8`)** — Customer profiles, credit limits & Pay Later dues
- **Cash & Accounts (`Ctrl+9`)** — Store expenses, POS shifts & monthly P&L summary
- **Reports & Export** — Period KPIs, top items, categories, payments & CSV export
- **Team & Roles** — Staff list & account creation
- **Settings & Hardware** — Server URL, printer discovery, 58/80mm paper, test receipt/label/drawer & offline SQLite stats
