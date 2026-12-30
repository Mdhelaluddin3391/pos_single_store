# ExiDash POS Direct Thermal Printer Service

This is the lightweight local hardware print bridge that connects the ExiDash POS Web Billing interface (`admin_web`) directly to physical USB ESC/POS thermal receipt printers (such as ATPOS-58, TVS, Epson, Xprinter, etc.).

---

## How it Works
1. **Zero-Driver Universal Compatibility**: Listens on `http://127.0.0.1:9123`.
2. **Instant Silent Printing**: Renders high-speed ESC/POS commands directly to `/dev/usb/lp0` or CUPS without opening standard browser print dialogs.
3. **Word-Boundary Text Wrapping**: Guarantees product names and bill details wrap smoothly without breaking or splitting words.
4. **Hardware Safety Guardrail**: Automatically detects 58mm (2-inch / 384 dot) print heads and prevents 80mm overflow buffer crashes.
5. **Private Network Access (PNA)**: Supports CORS & modern browser security policies, enabling secure print triggers from both `localhost` and remote production domains (`https://admin-exidash.feroxtimes.com`).

---

## Quick Setup on Any Counter Machine

### 1. Requirements
* Python 3
* CUPS printer daemon (`cups`, `printer-driver-all`)
* Python packages: `pip install qrcode pillow`

### 2. Manual Run (Testing)
```bash
python3 pos_thermal_service.py
```

### 3. Install as Background Service (Runs on boot)
```bash
mkdir -p ~/.config/systemd/user
cp exidash-thermal-printer.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now exidash-thermal-printer.service
```

### 4. Check Status
```bash
curl http://127.0.0.1:9123/status
```
