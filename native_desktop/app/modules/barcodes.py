"""Pure native Qt 6 GTIN, Template & Bulk Label Studio + Auto Bin Generator & Bin Label Printing.
Features:
  - Industry label size templates (Grocery 50x25, 2-up, Compact 40x30, Apparel Hang-Tag 50x75,
    Clothing Tag 38x50, Boutique 40x60, Shelf Strip 100x30, Shipping 100x150, Custom)
  - Multi-select Bulk Product Barcode Printing with per-row copy counts, Match Stock Qty, Category/Brand filters
  - Automatic Bulk Bin Creation (/admin/locations/bulk-create/) & Bulk Bin Label Printing (when Bin Tracking ON)
"""
from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPageLayout, QPageSize, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..api_client import api
from ..config import fmt_inr, load_config
from ..feature_flags import persist_store_features_locally, resolve_features, subscribe_settings_change, unsubscribe_settings_change
from ..utils.barcode_encoder import encode_barcode_bits, secret_cost_cipher
from ..utils.weight_barcode import get_presets_for_unit, plu_for_item
from ..hardware import (
    discover_printers,
    extract_printer_target,
    list_printers,
    print_apparel_hangtag,
    print_barcode_labels,
    print_test_label,
)
from ..widgets.common import (
    FreeDialog,
    confirm,
    make_btn,
    make_page_header,
    make_table,
    set_cell,
    show_error,
    show_info,
    unwrap_list,
)
from ..workers import run_async

# (label, width_mm, height_mm, gap_mm, columns, label_type)
PRODUCT_LABEL_TEMPLATES = [
    ("Grocery Standard — 50×25 mm (1-up)", 50, 25, 2, 1, "standard"),
    ("Grocery Twin Roll — 50×25 mm (2-up)", 50, 25, 2, 2, "standard"),
    ("Compact Product — 40×30 mm (1-up)", 40, 30, 2, 1, "standard"),
    ("Pharmacy Micro-Strip — 35×15 mm (2-up)", 35, 15, 2, 2, "pharmacy"),
    ("Mini / Spice / Bottle — 38×25 mm (2-up)", 38, 25, 2, 2, "standard"),
    ("Jewellery / Optical Dumbbell — 72×10 mm", 72, 10, 2, 1, "jewellery"),
    ("Jewellery Dumbbell Wide — 80×12 mm", 80, 12, 2, 1, "jewellery"),
    ("Clothing / Apparel Hang-Tag — 50×75 mm", 50, 75, 3, 1, "standard"),
    ("Garment / Footwear Tag — 38×50 mm (1-up)", 38, 50, 2, 1, "standard"),
    ("Electronics Dual-IMEI — 50×30 mm (1-up)", 50, 30, 2, 1, "electronics"),
    ("Bakery Fresh Pack — 50×35 mm (1-up)", 50, 35, 2, 1, "standard"),
    ("Shelf-Edge Price Talker — 100×30 mm", 100, 30, 2, 1, "shelf"),
    ("Shipping / Carton Box — 100×150 mm", 100, 150, 3, 1, "standard"),
    ("Custom Size", 0, 0, 2, 1, "standard"),
]

BIN_LABEL_TEMPLATES = [
    ("Bin Large — 100×50 mm (1-up)", 100, 50, 3, 1),
    ("Bin Medium — 75×50 mm (1-up)", 75, 50, 2, 1),
    ("Shelf Edge Bin — 100×30 mm (1-up)", 100, 30, 2, 1),
    ("Compact Bin — 50×25 mm (1-up)", 50, 25, 2, 1),
    ("Custom Size", 0, 0, 2, 1),
]


class _BarcodeBarsWidget(QWidget):
    """Crisp vector barcode preview rendered with QPainter (zero missing-glyph boxes)."""
    def __init__(self, height: int = 38, parent=None):
        super().__init__(parent)
        self._code = "8901234567890"
        self.setFixedHeight(height)
        self.setMinimumWidth(140)

    def set_code(self, code: str):
        self._code = str(code or "8901234567890")
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#0F172A"))
        bits = encode_barcode_bits(self._code)
        if not bits:
            return
        w = max(80.0, float(self.width()) - 16.0)
        mod_w = w / max(1, len(bits))
        x0 = (float(self.width()) - len(bits) * mod_w) / 2.0
        h = float(self.height()) - 2.0
        i = 0
        n = len(bits)
        while i < n:
            if bits[i] == "1":
                j = i + 1
                while j < n and bits[j] == "1":
                    j += 1
                p.drawRect(QRectF(x0 + i * mod_w, 1.0, max(0.8, (j - i) * mod_w), h))
                i = j
            else:
                i += 1


def _render_apparel_tag_painter(p: QPainter, rect: QRectF, tag: dict, draw_hole: bool = True):
    """Draw a real garment/clothing hang-tag (works identically for live preview & A4 PDF sheets!)."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()
    # White tag surface + hairline cut border
    p.setPen(QPen(QColor("#94A3B8"), max(0.8, w * 0.004), Qt.PenStyle.DashLine if not draw_hole else Qt.PenStyle.SolidLine))
    p.setBrush(QColor("#FFFFFF"))
    p.drawRoundedRect(rect, 8 if draw_hole else 3, 8 if draw_hole else 3)

    pad = w * 0.075
    cx = x + pad
    cw = w - 2 * pad
    cy = y + pad * 0.6
    layout = str(tag.get("layout") or "hangtag")
    dark = QColor("#0F172A")
    muted = QColor("#475569")

    # Punch-hole circle like a real retail clothing hang-tag
    if draw_hole and layout != "washcare":
        hr = max(4.0, w * 0.036)
        p.setPen(QPen(QColor("#94A3B8"), 1.0))
        p.setBrush(QColor("#E2E8F0"))
        p.drawEllipse(QRectF(x + (w - 2 * hr) / 2, cy, 2 * hr, 2 * hr))
        cy += 2 * hr + pad * 0.55

    # Store name
    p.setPen(dark)
    f_st = QFont("Sans Serif")
    f_st.setPixelSize(max(7, int(w * 0.068)))
    f_st.setBold(True)
    p.setFont(f_st)
    store_txt = str(tag.get("store_name") or "YOUR STORE").upper()[:24]
    p.drawText(QRectF(cx, cy, cw, h * 0.07), Qt.AlignmentFlag.AlignCenter, store_txt)
    cy += h * 0.075

    # S | M | L | XL size grid with inverted active box!
    size_val = str(tag.get("size") or "M").strip().upper()
    if layout != "washcare" and tag.get("show_size_grid", True):
        sizes = ["S", "M", "L", "XL"]
        if size_val and size_val not in sizes:
            sizes = ["S", "M", "L", size_val[:4]]
        box_h = h * 0.088
        bw = cw / len(sizes)
        f_sz = QFont("Sans Serif")
        f_sz.setPixelSize(max(6, int(w * 0.060)))
        f_sz.setBold(True)
        p.setFont(f_sz)
        for i, sz in enumerate(sizes):
            sr = QRectF(cx + i * bw, cy, bw, box_h)
            if sz == size_val:
                p.setBrush(dark)
                p.setPen(QPen(dark, 1.0))
                p.drawRect(sr)
                p.setPen(QColor("#FFFFFF"))
            else:
                p.setBrush(QColor("#FFFFFF"))
                p.setPen(QPen(dark, 1.0))
                p.drawRect(sr)
                p.setPen(dark)
            p.drawText(sr, Qt.AlignmentFlag.AlignCenter, sz)
        cy += box_h + h * 0.03

    # Style / Color metadata
    f_sm = QFont("Sans Serif")
    f_sm.setPixelSize(max(6, int(w * 0.044)))
    p.setFont(f_sm)
    p.setPen(muted)
    if tag.get("show_style_color", True):
        parts_row = []
        if tag.get("style_code"):
            parts_row.append(str(tag["style_code"]))
        if tag.get("color"):
            parts_row.append(str(tag["color"]).upper())
        if parts_row:
            p.drawText(QRectF(cx, cy, cw, h * 0.048), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "  ·  ".join(parts_row)[:34])
            cy += h * 0.05

    # Garment title
    f_nm = QFont("Sans Serif")
    f_nm.setPixelSize(max(7, int(w * 0.056)))
    f_nm.setBold(True)
    p.setFont(f_nm)
    p.setPen(dark)
    p.drawText(QRectF(cx, cy, cw, h * 0.065), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, str(tag.get("name") or "Garment Item")[:28])
    cy += h * 0.062

    # Net Qty
    p.setFont(f_sm)
    p.setPen(muted)
    if tag.get("show_net_qty", True) and tag.get("net_qty"):
        p.drawText(QRectF(cx, cy, cw, h * 0.042), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, f"Net Quantity: {tag['net_qty']}")
        cy += h * 0.046

    # Wash-care / Fabric block
    if layout == "washcare" or tag.get("show_wash_care", False):
        fab = str(tag.get("fabric") or "100% Cotton")
        wc = str(tag.get("wash_care") or "Cold wash · Do not bleach · Do not iron")
        p.setPen(dark)
        f_wc = QFont("Sans Serif")
        f_wc.setPixelSize(max(5, int(w * 0.039)))
        p.setFont(f_wc)
        p.drawText(QRectF(cx, cy, cw, h * 0.042), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, f"Fabric: {fab}"[:36])
        cy += h * 0.042
        p.setPen(muted)
        p.drawText(QRectF(cx, cy, cw, h * 0.075), Qt.TextFlag.TextWordWrap, wc[:70])
        cy += h * 0.082

    # Barcode + optional QR code side-by-side
    code = str(tag.get("barcode") or "8901234567890")
    show_qr = bool(tag.get("show_qr", True)) and layout != "boutique"
    qr_size = min(cw * 0.30, h * 0.16) if show_qr else 0.0
    bc_w = cw - (qr_size + w * 0.04 if show_qr else 0.0)
    bc_h = min(h * 0.20, h - (cy - y) - (h * 0.19 if layout != "washcare" else h * 0.06))
    bc_h = max(24.0, bc_h)

    # Real ISO/IEC 15417 Code-128B / GS1 EAN-13 vector barcode bars (100% scannable!)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(dark)
    bits = encode_barcode_bits(code)
    ux = bc_w / max(1, len(bits))
    i = 0
    n = len(bits)
    while i < n:
        if bits[i] == "1":
            j = i + 1
            while j < n and bits[j] == "1":
                j += 1
            p.drawRect(QRectF(cx + i * ux, cy + 2, max(0.7, (j - i) * ux), bc_h - 4))
            i = j
        else:
            i += 1

    # Optional crisp QR code on the right
    if show_qr and qr_size > 12:
        try:
            import qrcode
            qr = qrcode.QRCode(border=1, box_size=4)
            qr.add_data(code)
            qr.make(fit=True)
            img = qr.make_image(fill_color="black", back_color="white").convert("RGB")
            data = img.tobytes("raw", "RGB")
            qim = QImage(data, img.size[0], img.size[1], img.size[0] * 3, QImage.Format.Format_RGB888)
            p.drawImage(QRectF(cx + cw - qr_size, cy + (bc_h - qr_size) / 2, qr_size, qr_size), qim)
        except Exception:
            pass

    cy += bc_h + 2
    f_cd = QFont("Monospace")
    f_cd.setPixelSize(max(6, int(w * 0.044)))
    f_cd.setBold(True)
    p.setFont(f_cd)
    p.setPen(dark)
    p.drawText(QRectF(cx, cy, bc_w, h * 0.048), Qt.AlignmentFlag.AlignCenter, code[:18])
    cy += h * 0.056

    # Bottom MRP band
    if layout != "washcare" and tag.get("mrp"):
        p.setPen(QPen(dark, max(0.8, w * 0.006)))
        p.drawLine(int(cx), int(cy), int(cx + cw), int(cy))
        cy += h * 0.02
        p.setPen(dark)
        f_lbl = QFont("Sans Serif")
        f_lbl.setPixelSize(max(5, int(w * 0.036)))
        f_lbl.setBold(True)
        p.setFont(f_lbl)
        p.drawText(QRectF(cx, cy, cw * 0.45, h * 0.05), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "MAX RETAIL PRICE")
        if tag.get("show_tax_note", True):
            f_tx = QFont("Sans Serif")
            f_tx.setPixelSize(max(5, int(w * 0.032)))
            p.setFont(f_tx)
            p.setPen(muted)
            p.drawText(QRectF(cx, cy + h * 0.042, cw * 0.50, h * 0.04), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "(Incl. of all taxes)")
        p.setPen(dark)
        f_mrp = QFont("Sans Serif")
        f_mrp.setPixelSize(max(9, int(w * 0.11)))
        f_mrp.setBold(True)
        p.setFont(f_mrp)
        p.drawText(QRectF(cx + cw * 0.42, cy - 2, cw * 0.58, h * 0.095), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"₹{tag['mrp']}")
    p.restore()


class _ApparelTagPreviewWidget(QWidget):
    """Live WYSIWYG clothing / garment hang-tag preview."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self._tag = {}
        self.setMinimumSize(250, 360)

    def set_tag(self, tag: dict):
        self._tag = dict(tag)
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        tw = min(self.width() - 16, 250)
        layout = str(self._tag.get("layout") or "hangtag")
        ratio = 1.50 if layout == "hangtag" else (1.32 if layout == "boutique" else 1.45)
        th = min(self.height() - 12, int(tw * ratio))
        tw = int(th / ratio)
        x0 = (self.width() - tw) // 2
        y0 = (self.height() - th) // 2
        _render_apparel_tag_painter(p, QRectF(x0, y0, tw, th), self._tag, draw_hole=True)


class BulkBinGeneratorDialog(FreeDialog):
    """Auto-generate up to 500 rack/shelf/bin locations via POST /api/admin/locations/bulk-create/."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Auto-Generate Store Bins & Rack Locations")
        self.setFixedWidth(480)
        self.created_info: dict | None = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)

        desc = QLabel(
            "Generate structured bin barcodes in bulk for racks and shelves.\n"
            "Format: <STORE>-<AISLE>-<RACK>-<SHELF>-<BIN> (max 500 per batch)."
        )
        desc.setWordWrap(True)
        desc.setStyleSheet("font-size: 12px; color: #94A3B8;")
        lay.addWidget(desc)

        form = QFormLayout()
        form.setSpacing(10)

        self.aisles_in = QLineEdit("A, B")
        self.aisles_in.setPlaceholderText("e.g. A, B, C  or  CHILL, GROC")
        form.addRow("Aisles / Zones *:", self.aisles_in)

        self.zone_name_in = QLineEdit()
        self.zone_name_in.setPlaceholderText("Optional (used when single aisle entered)")
        form.addRow("Zone Name:", self.zone_name_in)

        rk_row = QHBoxLayout()
        self.rack_from = QSpinBox(); self.rack_from.setRange(1, 999); self.rack_from.setValue(1)
        self.rack_to = QSpinBox(); self.rack_to.setRange(1, 999); self.rack_to.setValue(3)
        rk_row.addWidget(self.rack_from)
        rk_row.addWidget(QLabel("to"))
        rk_row.addWidget(self.rack_to)
        form.addRow("Rack Range:", rk_row)

        self.shelves_spin = QSpinBox(); self.shelves_spin.setRange(1, 26); self.shelves_spin.setValue(3)
        self.shelves_spin.setSuffix(" (A, B, C…)")
        form.addRow("Shelves / Rack:", self.shelves_spin)

        self.bins_spin = QSpinBox(); self.bins_spin.setRange(1, 50); self.bins_spin.setValue(2)
        self.bins_spin.setSuffix(" bins")
        form.addRow("Bins / Shelf:", self.bins_spin)

        lay.addLayout(form)

        self.preview_lbl = QLabel("")
        self.preview_lbl.setWordWrap(True)
        self.preview_lbl.setStyleSheet(
            "background: #0F2B1D; color: #86EFAC; border: 1px solid #166534; "
            "border-radius: 8px; padding: 9px 12px; font-size: 12px; font-weight: 600;"
        )
        lay.addWidget(self.preview_lbl)

        btns = QHBoxLayout()
        btns.addStretch()
        btns.addWidget(make_btn("Cancel", "", self.reject))
        self.gen_btn = make_btn("Generate Bins Now", "SuccessBtn", self._generate, icon_name="plus")
        btns.addWidget(self.gen_btn)
        lay.addLayout(btns)

        for w in (self.aisles_in, self.rack_from, self.rack_to, self.shelves_spin, self.bins_spin):
            if isinstance(w, QLineEdit):
                w.textChanged.connect(self._update_count)
            else:
                w.valueChanged.connect(self._update_count)
        self._update_count()

    def _update_count(self):
        aisles = [a.strip().upper() for a in self.aisles_in.text().split(",") if a.strip()]
        r1, r2 = self.rack_from.value(), self.rack_to.value()
        s_cnt, b_cnt = self.shelves_spin.value(), self.bins_spin.value()
        if not aisles or r2 < r1:
            self.preview_lbl.setText("Enter at least one aisle and a valid rack range.")
            self.preview_lbl.setStyleSheet(
                "background: #450A0A; color: #FCA5A5; border: 1px solid #7F1D1D; "
                "border-radius: 8px; padding: 9px 12px; font-size: 12px; font-weight: 600;"
            )
            self.gen_btn.setEnabled(False)
            return
        total = len(aisles) * (r2 - r1 + 1) * s_cnt * b_cnt
        sample = f"ST-{aisles[0]}-{r1}-A-1"
        if total > 500:
            self.preview_lbl.setText(f"Too many bins: {total} (max 500 per batch). Narrow the range.")
            self.preview_lbl.setStyleSheet(
                "background: #450A0A; color: #FCA5A5; border: 1px solid #7F1D1D; "
                "border-radius: 8px; padding: 9px 12px; font-size: 12px; font-weight: 600;"
            )
            self.gen_btn.setEnabled(False)
        else:
            self.preview_lbl.setText(f"Will create up to {total} bins  ·  Example: {sample}")
            self.preview_lbl.setStyleSheet(
                "background: #0F2B1D; color: #86EFAC; border: 1px solid #166534; "
                "border-radius: 8px; padding: 9px 12px; font-size: 12px; font-weight: 600;"
            )
            self.gen_btn.setEnabled(True)

    def _generate(self):
        payload = {
            "aisles": self.aisles_in.text().strip(),
            "zone_name": self.zone_name_in.text().strip(),
            "rack_from": int(self.rack_from.value()),
            "rack_to": int(self.rack_to.value()),
            "shelves_count": int(self.shelves_spin.value()),
            "bins_per_shelf": int(self.bins_spin.value()),
        }
        sid = load_config().get("active_store_id")
        if sid:
            payload["store"] = sid
        self.gen_btn.setEnabled(False)
        self.gen_btn.setText("Generating…")

        def on_ok(res):
            self.created_info = res if isinstance(res, dict) else {}
            show_info(self, "Bins Created", self.created_info.get("message") or "Bins generated successfully.")
            self.accept()

        def on_err(msg):
            self.gen_btn.setEnabled(True)
            self.gen_btn.setText("Generate Bins Now")
            show_error(self, "Bin Generation Failed", msg)

        run_async(api.post, on_success=on_ok, on_error=on_err, path="/admin/locations/bulk-create/", json_body=payload)


class AddSingleBinDialog(FreeDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Add Single Bin Location")
        self.setFixedWidth(400)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(10)

        form = QFormLayout()
        self.aisle_in = QLineEdit("A")
        self.zone_in = QLineEdit()
        self.zone_in.setPlaceholderText("Optional friendly name (e.g. Snacks)")
        self.rack_in = QSpinBox(); self.rack_in.setRange(1, 999); self.rack_in.setValue(1)
        self.shelf_in = QLineEdit("A")
        self.bin_in = QSpinBox(); self.bin_in.setRange(1, 999); self.bin_in.setValue(1)
        form.addRow("Aisle / Zone Code *:", self.aisle_in)
        form.addRow("Zone Name:", self.zone_in)
        form.addRow("Rack #:", self.rack_in)
        form.addRow("Shelf Code *:", self.shelf_in)
        form.addRow("Bin #:", self.bin_in)
        lay.addLayout(form)

        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(make_btn("Cancel", "", self.reject))
        row.addWidget(make_btn("Add Bin", "PrimaryBtn", self._save))
        lay.addLayout(row)

    def _save(self):
        aisle = self.aisle_in.text().strip().upper()
        shelf = self.shelf_in.text().strip().upper()
        if not aisle or not shelf:
            show_error(self, "Validation", "Aisle and Shelf codes are required.")
            return
        payload = {
            "aisle": aisle,
            "zone_name": self.zone_in.text().strip(),
            "rack": int(self.rack_in.value()),
            "shelf": shelf,
            "bin": int(self.bin_in.value()),
        }
        sid = load_config().get("active_store_id")
        if sid:
            payload["store"] = sid
        run_async(
            api.post,
            on_success=lambda r: (
                show_info(self, "Bin Saved", f"Bin ready: {(r or {}).get('barcode') or ''}"),
                self.accept(),
            ),
            on_error=lambda m: show_error(self, "Error", m),
            path="/admin/locations/",
            json_body=payload,
        )


class BarcodesModule(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.items: list[dict] = []
        self.categories: list[dict] = []
        self.brands: list[dict] = []
        self.bins: list[dict] = []
        self._prod_copies: dict[int, int] = {}
        self._prod_checked: set[int] = set()
        self._bin_copies: dict[int, int] = {}
        self._bin_checked: set[int] = set()
        self._rendering_prod = False
        self._rendering_bin = False
        self._syncing_tpl = False
        self._bin_enabled = False

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 14, 20, 14)
        root.setSpacing(10)

        hdr, actions = make_page_header(
            "GTIN & Label Studio",
            "Store-type templates (Jewellery Dumbbell, Apparel Hang-Tags, Pharmacy Strip, Grocery & Bin), custom templates & calibration",
        )
        actions.addWidget(make_btn("Save Template…", "", self._save_custom_template))
        actions.addWidget(make_btn("Load Template…", "", self._load_custom_template))
        actions.addWidget(make_btn("Alignment Ruler", "", self._print_alignment_ruler))
        actions.addWidget(make_btn("Print Test Label", "", self._test_label))
        actions.addWidget(make_btn("Refresh All", "", self.on_show, icon_name="refresh"))
        root.addLayout(hdr)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        self.tabs.addTab(self._build_products_tab(), "Product Labels (Bulk && Single)")
        self._apparel_tab = self._build_apparel_tab()
        self.tabs.addTab(self._apparel_tab, "Apparel Hang-Tags")
        self._loose_tab = self._build_loose_tab()
        self.tabs.addTab(self._loose_tab, "Loose Weight Stickers")
        self._bins_tab = self._build_bins_tab()
        self.tabs.addTab(self._bins_tab, "Bin && Rack Labels")

        # Hide optional tabs based on active Store-Type Feature Matrix
        self._apply_feature_flags()
        subscribe_settings_change(self._apply_feature_flags)

    def _apply_feature_flags(self, store_data: dict | None = None):
        feats = resolve_features(store_data)
        self._bin_enabled = bool(feats.get("bin_tracking", False))
        self.tabs.setTabVisible(self.tabs.indexOf(self._apparel_tab), bool(feats.get("apparel_hang_tags", False)))
        self.tabs.setTabVisible(self.tabs.indexOf(self._loose_tab), bool(feats.get("loose_items", False)))
        self.tabs.setTabVisible(self.tabs.indexOf(self._bins_tab), self._bin_enabled)
        # If the currently selected tab got hidden, bounce cleanly to Product Labels tab 0
        if not self.tabs.isTabVisible(self.tabs.currentIndex()):
            self.tabs.setCurrentIndex(0)

    # ── TAB 1: Product Barcode Labels (Templates + Bulk Multi-Select) ────────
    def _build_products_tab(self) -> QWidget:
        tab = QWidget()
        tl = QVBoxLayout(tab)
        tl.setContentsMargins(0, 0, 0, 0)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(1)

        # LEFT: Search + Filters + Multi-Select Bulk Table
        left_card = QFrame()
        left_card.setObjectName("FlatPane")
        ll = QVBoxLayout(left_card)
        ll.setContentsMargins(12, 12, 12, 12)
        ll.setSpacing(8)

        filter_row = QHBoxLayout()
        self._prod_search_timer = QTimer(self)
        self._prod_search_timer.setSingleShot(True)
        self._prod_search_timer.setInterval(120)
        self._prod_search_timer.timeout.connect(self._render_products)
        self.search_in = QLineEdit()
        self.search_in.setMinimumHeight(36)
        self.search_in.setPlaceholderText("Scan GTIN, SKU, or search product name…")
        self.search_in.textChanged.connect(lambda _: self._prod_search_timer.start())
        self.search_in.returnPressed.connect(self._on_scan_pick)
        filter_row.addWidget(self.search_in, 2)

        self.cat_filter = QComboBox()
        self.cat_filter.setMinimumHeight(36)
        self.cat_filter.addItem("All Categories", None)
        self.cat_filter.currentIndexChanged.connect(self._render_products)
        filter_row.addWidget(self.cat_filter, 1)

        self.brand_filter = QComboBox()
        self.brand_filter.setMinimumHeight(36)
        self.brand_filter.addItem("All Brands", None)
        self.brand_filter.currentIndexChanged.connect(self._render_products)
        filter_row.addWidget(self.brand_filter, 1)
        ll.addLayout(filter_row)

        bulk_bar = QHBoxLayout()
        bulk_bar.addWidget(make_btn("Select All", "", self._prod_select_all))
        bulk_bar.addWidget(make_btn("Clear", "", self._prod_clear_sel))
        bulk_bar.addSpacing(8)
        bulk_bar.addWidget(QLabel("Set Qty:"))
        self.batch_qty_spin = QSpinBox()
        self.batch_qty_spin.setRange(1, 500)
        self.batch_qty_spin.setValue(1)
        self.batch_qty_spin.setFixedWidth(74)
        bulk_bar.addWidget(self.batch_qty_spin)
        bulk_bar.addWidget(make_btn("Apply", "", self._apply_batch_qty))
        bulk_bar.addWidget(make_btn("Match Stock", "", self._match_stock_qty))
        bulk_bar.addStretch()
        ll.addLayout(bulk_bar)

        self.prod_tbl = make_table(
            ["", "Product Name", "GTIN", "Category", "MRP", "Stock", "Copies"],
            stretch_cols=[1],
            row_height=34,
        )
        self.prod_tbl.setColumnWidth(0, 38)
        self.prod_tbl.setColumnWidth(4, 80)
        self.prod_tbl.setColumnWidth(5, 68)
        self.prod_tbl.setColumnWidth(6, 72)
        self.prod_tbl.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.SelectedClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
        )
        self.prod_tbl.itemChanged.connect(self._on_prod_item_changed)
        self.prod_tbl.itemSelectionChanged.connect(self._on_row_selected)
        ll.addWidget(self.prod_tbl, 1)

        self.prod_summary_lbl = QLabel("Selected: 0 products · 0 stickers total")
        self.prod_summary_lbl.setStyleSheet("font-size: 12px; font-weight: 600; color: #86EFAC;")
        ll.addWidget(self.prod_summary_lbl)
        splitter.addWidget(left_card)

        # RIGHT: Printer, Industry Size Template & Live Preview (scrollable on short screens!)
        right_card = QFrame()
        right_card.setObjectName("FlatPaneAlt")
        right_card.setMinimumWidth(390)
        right_outer = QVBoxLayout(right_card)
        right_outer.setContentsMargins(0, 0, 0, 14)
        right_outer.setSpacing(8)

        right_sc = QScrollArea()
        right_sc.setWidgetResizable(True)
        right_sc.setFrameShape(QFrame.Shape.NoFrame)
        right_sc.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        right_sc.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        right_body = QWidget()
        right_body.setObjectName("BarcodeSetupBody")
        right_body.setStyleSheet("QWidget#BarcodeSetupBody { background: transparent; }")
        rl = QVBoxLayout(right_body)
        rl.setContentsMargins(18, 14, 18, 10)
        rl.setSpacing(10)
        right_sc.setWidget(right_body)
        right_outer.addWidget(right_sc, 1)

        t_lbl = QLabel("Label Template & Print Setup")
        t_lbl.setStyleSheet("font-size: 14.5px; font-weight: 700;")
        rl.addWidget(t_lbl)

        form = QFormLayout()
        form.setSpacing(8)

        self.printer_cb = QComboBox()
        self.printer_cb.setEditable(True)
        self.printer_cb.setPlaceholderText("Select printer or tcp://192.168.1.50:9100")
        form.addRow("Target Printer:", self.printer_cb)

        self.proto_cb = QComboBox()
        self.proto_cb.addItems(["auto", "tspl", "zpl", "epl2", "cpcl", "escpos"])
        form.addRow("Protocol:", self.proto_cb)

        self.tpl_cb = QComboBox()
        for label, w, h, g, c, lt in PRODUCT_LABEL_TEMPLATES:
            self.tpl_cb.addItem(label, (w, h, g, c, lt))
        self.tpl_cb.currentIndexChanged.connect(self._on_product_tpl_changed)
        form.addRow("Size Template:", self.tpl_cb)

        dim_row = QHBoxLayout()
        dim_row.setSpacing(6)
        self.w_spin = QSpinBox(); self.w_spin.setRange(10, 120); self.w_spin.setValue(50); self.w_spin.setSuffix("W")
        self.h_spin = QSpinBox(); self.h_spin.setRange(8, 160); self.h_spin.setValue(25); self.h_spin.setSuffix("H")
        self.gap_spin = QSpinBox(); self.gap_spin.setRange(0, 10); self.gap_spin.setValue(2); self.gap_spin.setSuffix("g")
        self.cols_spin = QSpinBox(); self.cols_spin.setRange(1, 2); self.cols_spin.setValue(1); self.cols_spin.setSuffix("up")
        for w in (self.w_spin, self.h_spin, self.gap_spin, self.cols_spin):
            w.setMinimumWidth(68)
            w.valueChanged.connect(self._on_manual_dim_changed)
            dim_row.addWidget(w, 1)
        form.addRow("Size (mm):", dim_row)

        cal_row = QHBoxLayout()
        cal_row.setSpacing(6)
        self.dpi_cb = QComboBox()
        self.dpi_cb.addItem("203 DPI", 203)
        self.dpi_cb.addItem("300 DPI", 300)
        self.sensor_cb = QComboBox()
        self.sensor_cb.addItem("Gap", "gap")
        self.sensor_cb.addItem("BlackMark", "blackmark")
        self.sensor_cb.addItem("Continuous", "continuous")
        self.darkness_spin = QSpinBox(); self.darkness_spin.setRange(1, 15); self.darkness_spin.setValue(10); self.darkness_spin.setPrefix("D:")
        self.ox_spin = QSpinBox(); self.ox_spin.setRange(-10, 10); self.ox_spin.setValue(0); self.ox_spin.setPrefix("X:")
        self.oy_spin = QSpinBox(); self.oy_spin.setRange(-10, 10); self.oy_spin.setValue(0); self.oy_spin.setPrefix("Y:")
        cal_row.addWidget(self.dpi_cb)
        cal_row.addWidget(self.sensor_cb)
        cal_row.addWidget(self.darkness_spin)
        cal_row.addWidget(self.ox_spin)
        cal_row.addWidget(self.oy_spin)
        form.addRow("Calibration:", cal_row)

        self.store_in = QLineEdit(load_config().get("receipt_header") or "")
        self.store_in.setPlaceholderText("Store name on sticker")
        form.addRow("Store Name:", self.store_in)

        self.subtitle_in = QLineEdit()
        self.subtitle_in.setPlaceholderText("Optional: Purity/Wt (22K · 4.2g), Size/Color, or Warranty")
        form.addRow("Tag Note:", self.subtitle_in)

        opt_row = QHBoxLayout()
        self.show_mrp_cb = QCheckBox("MRP"); self.show_mrp_cb.setChecked(True)
        self.show_sell_cb = QCheckBox("Selling"); self.show_sell_cb.setChecked(True)
        self.show_exp_cb = QCheckBox("Batch/Exp"); self.show_exp_cb.setChecked(False)
        self.show_cipher_cb = QCheckBox("Cost Code"); self.show_cipher_cb.setChecked(False)
        opt_row.addWidget(self.show_mrp_cb)
        opt_row.addWidget(self.show_sell_cb)
        opt_row.addWidget(self.show_exp_cb)
        opt_row.addWidget(self.show_cipher_cb)
        opt_row.addStretch()
        form.addRow("Fields:", opt_row)

        self.cipher_word_in = QLineEdit("BLACKHORSE")
        self.cipher_word_in.setMaxLength(10)
        self.cipher_word_in.setPlaceholderText("10-letter unique cipher key (e.g. BLACKHORSE)")
        form.addRow("Cost Cipher Key:", self.cipher_word_in)

        # Single-item quick override
        self.name_in = QLineEdit()
        self.name_in.setPlaceholderText("Click any row for single preview / override")
        self.code_in = QLineEdit()
        self.code_in.setPlaceholderText("Barcode / GTIN value")
        self.mrp_in = QLineEdit()
        self.mrp_in.setPlaceholderText("MRP")
        self.sell_in = QLineEdit()
        self.sell_in.setPlaceholderText("Selling Price")
        self.copies_spin = QSpinBox(); self.copies_spin.setRange(1, 500); self.copies_spin.setValue(1)
        form.addRow("Preview Item:", self.name_in)
        form.addRow("Barcode Value:", self.code_in)
        sm_row = QHBoxLayout()
        sm_row.addWidget(self.mrp_in, 1)
        sm_row.addWidget(self.sell_in, 1)
        sm_row.addWidget(QLabel("Qty:"))
        sm_row.addWidget(self.copies_spin)
        form.addRow("MRP / Rate / Qty:", sm_row)

        rl.addLayout(form)

        # Live Aspect-Aware Sticker Preview
        pv_wrap = QHBoxLayout()
        pv_wrap.addStretch()
        self.preview_box = QFrame()
        self.preview_box.setMinimumWidth(250)
        self.preview_box.setStyleSheet("QFrame { background: #FFFFFF; border: 1.5px dashed #64748B; border-radius: 8px; }")
        pl = QVBoxLayout(self.preview_box)
        pl.setContentsMargins(14, 12, 14, 12)
        pl.setSpacing(3)
        self.pv_size_badge = QLabel("50 × 25 mm · 1-up")
        self.pv_size_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pv_size_badge.setStyleSheet("font-size: 9px; font-weight: 700; color: #64748B; border: none;")
        self.pv_store = QLabel(self.store_in.text() or "FINOVAPOS STORE")
        self.pv_store.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pv_store.setStyleSheet("font-size: 9.5px; font-weight: 700; color: #475569; border: none;")
        self.pv_name = QLabel("Select a product to preview")
        self.pv_name.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pv_name.setWordWrap(True)
        self.pv_name.setStyleSheet("font-size: 12px; font-weight: 800; color: #0F172A; border: none;")
        self.pv_sub = QLabel("")
        self.pv_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pv_sub.setStyleSheet("font-size: 10px; font-weight: 600; color: #334155; border: none;")
        self.pv_sub.hide()
        self.pv_bars = _BarcodeBarsWidget(38)
        self.pv_code = QLabel("8901234567890")
        self.pv_code.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pv_code.setStyleSheet("font-size: 10.5px; font-weight: 700; color: #1E293B; border: none;")
        self.pv_price = QLabel("MRP ₹0.00")
        self.pv_price.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pv_price.setStyleSheet("font-size: 11.5px; font-weight: 800; color: #15803D; border: none;")
        for w in (self.pv_size_badge, self.pv_store, self.pv_name, self.pv_sub, self.pv_bars, self.pv_code, self.pv_price):
            pl.addWidget(w)
        pv_wrap.addWidget(self.preview_box)
        pv_wrap.addStretch()
        rl.addLayout(pv_wrap)

        for inp in (self.name_in, self.code_in, self.mrp_in, self.sell_in, self.store_in, self.subtitle_in):
            inp.textChanged.connect(self._update_preview)
        self.show_mrp_cb.toggled.connect(self._update_preview)
        self.show_sell_cb.toggled.connect(self._update_preview)

        rl.addStretch()

        btn_pad = QVBoxLayout()
        btn_pad.setContentsMargins(18, 4, 18, 0)
        btn_pad.setSpacing(8)
        self.bulk_print_btn = make_btn("Print Selected Bulk (0 stickers)", "SuccessBtn", self._print_bulk_selected, icon_name="printer")
        self.bulk_print_btn.setMinimumHeight(42)
        self.bulk_print_btn.setEnabled(False)
        btn_pad.addWidget(self.bulk_print_btn)

        self.print_btn = make_btn("Print Single Preview", "", self._print_single_preview, icon_name="printer")
        self.print_btn.setMinimumHeight(36)
        btn_pad.addWidget(self.print_btn)

        self.sheet_print_btn = make_btn("Print Sticker Sheet (Office / PDF)…", "", self._print_office_sticker_sheet, icon_name="receipt")
        self.sheet_print_btn.setMinimumHeight(34)
        btn_pad.addWidget(self.sheet_print_btn)
        right_outer.addLayout(btn_pad)

        splitter.addWidget(right_card)
        splitter.setStretchFactor(0, 7)
        splitter.setStretchFactor(1, 5)
        splitter.setSizes([760, 500])
        tl.addWidget(splitter, 1)
        return tab

    # ── TAB 2: Auto Bin Generator & Bin Label Printing ───────────────────────
    def _build_bins_tab(self) -> QWidget:
        tab = QWidget()
        tl = QVBoxLayout(tab)
        tl.setContentsMargins(0, 0, 0, 0)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(1)

        left_card = QFrame()
        left_card.setObjectName("FlatPane")
        ll = QVBoxLayout(left_card)
        ll.setContentsMargins(12, 12, 12, 12)
        ll.setSpacing(8)

        top_bar = QHBoxLayout()
        self._bin_search_timer = QTimer(self)
        self._bin_search_timer.setSingleShot(True)
        self._bin_search_timer.setInterval(120)
        self._bin_search_timer.timeout.connect(self._render_bins)
        self.bin_search = QLineEdit()
        self.bin_search.setMinimumHeight(36)
        self.bin_search.setPlaceholderText("Search bin barcode, aisle, zone, or rack…")
        self.bin_search.textChanged.connect(lambda _: self._bin_search_timer.start())
        top_bar.addWidget(self.bin_search, 2)

        self.zone_filter = QComboBox()
        self.zone_filter.setMinimumHeight(36)
        self.zone_filter.addItem("All Aisles", None)
        self.zone_filter.currentIndexChanged.connect(self._render_bins)
        top_bar.addWidget(self.zone_filter, 1)
        ll.addLayout(top_bar)

        act_bar = QHBoxLayout()
        act_bar.addWidget(make_btn("Auto-Generate Bins", "SuccessBtn", self._open_bulk_bin_gen, icon_name="plus"))
        act_bar.addWidget(make_btn("+ Add Single Bin", "", self._open_single_bin_add))
        act_bar.addSpacing(8)
        act_bar.addWidget(make_btn("Select All", "", self._bin_select_all))
        act_bar.addWidget(make_btn("Clear", "", self._bin_clear_sel))
        act_bar.addStretch()
        act_bar.addWidget(make_btn("Delete Empty Bin", "DangerBtn", self._delete_selected_bin))
        ll.addLayout(act_bar)

        self.bin_tbl = make_table(
            ["", "Bin Barcode", "Aisle / Zone", "Rack", "Shelf", "Bin #", "SKUs", "Units", "Copies"],
            stretch_cols=[1, 2],
            row_height=34,
        )
        self.bin_tbl.setColumnWidth(0, 38)
        self.bin_tbl.setColumnWidth(3, 56)
        self.bin_tbl.setColumnWidth(4, 56)
        self.bin_tbl.setColumnWidth(5, 56)
        self.bin_tbl.setColumnWidth(6, 56)
        self.bin_tbl.setColumnWidth(7, 68)
        self.bin_tbl.setColumnWidth(8, 68)
        self.bin_tbl.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.SelectedClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
        )
        self.bin_tbl.itemChanged.connect(self._on_bin_item_changed)
        self.bin_tbl.itemSelectionChanged.connect(self._update_bin_preview)
        ll.addWidget(self.bin_tbl, 1)

        self.bin_summary_lbl = QLabel("Selected: 0 bins · 0 stickers total")
        self.bin_summary_lbl.setStyleSheet("font-size: 12px; font-weight: 600; color: #86EFAC;")
        ll.addWidget(self.bin_summary_lbl)
        splitter.addWidget(left_card)

        right_card = QFrame()
        right_card.setObjectName("FlatPaneAlt")
        right_card.setMinimumWidth(360)
        right_outer = QVBoxLayout(right_card)
        right_outer.setContentsMargins(0, 0, 0, 14)
        right_outer.setSpacing(8)

        right_sc = QScrollArea()
        right_sc.setWidgetResizable(True)
        right_sc.setFrameShape(QFrame.Shape.NoFrame)
        right_sc.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        right_sc.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        right_body = QWidget()
        right_body.setObjectName("BarcodeSetupBody")
        right_body.setStyleSheet("QWidget#BarcodeSetupBody { background: transparent; }")
        rl = QVBoxLayout(right_body)
        rl.setContentsMargins(18, 16, 18, 10)
        rl.setSpacing(10)
        right_sc.setWidget(right_body)
        right_outer.addWidget(right_sc, 1)

        lbl = QLabel("Bin & Rack Sticker Setup")
        lbl.setStyleSheet("font-size: 14.5px; font-weight: 700;")
        rl.addWidget(lbl)

        form = QFormLayout()
        form.setSpacing(9)
        self.bin_printer_cb = QComboBox()
        self.bin_printer_cb.setEditable(True)
        form.addRow("Target Printer:", self.bin_printer_cb)

        self.bin_proto_cb = QComboBox()
        self.bin_proto_cb.addItems(["auto", "tspl", "zpl", "escpos"])
        form.addRow("Protocol:", self.bin_proto_cb)

        self.bin_tpl_cb = QComboBox()
        for label, w, h, g, c in BIN_LABEL_TEMPLATES:
            self.bin_tpl_cb.addItem(label, (w, h, g, c))
        self.bin_tpl_cb.currentIndexChanged.connect(self._on_bin_tpl_changed)
        form.addRow("Bin Label Size:", self.bin_tpl_cb)

        bd_row = QHBoxLayout()
        self.bin_w_spin = QSpinBox(); self.bin_w_spin.setRange(25, 120); self.bin_w_spin.setValue(100); self.bin_w_spin.setSuffix("W")
        self.bin_h_spin = QSpinBox(); self.bin_h_spin.setRange(20, 120); self.bin_h_spin.setValue(50); self.bin_h_spin.setSuffix("H")
        self.bin_gap_spin = QSpinBox(); self.bin_gap_spin.setRange(0, 10); self.bin_gap_spin.setValue(3); self.bin_gap_spin.setSuffix("g")
        for w in (self.bin_w_spin, self.bin_h_spin, self.bin_gap_spin):
            w.valueChanged.connect(self._update_bin_preview)
            bd_row.addWidget(w)
        form.addRow("Dimensions:", bd_row)
        rl.addLayout(form)

        # Bin Label Live Preview
        bpv = QFrame()
        bpv.setStyleSheet("QFrame { background: #FFFFFF; border: 1.5px dashed #64748B; border-radius: 8px; }")
        bpl = QVBoxLayout(bpv)
        bpl.setContentsMargins(16, 14, 16, 14)
        bpl.setSpacing(4)
        self.bpv_store = QLabel("STORE BIN LOCATION")
        self.bpv_store.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.bpv_store.setStyleSheet("font-size: 9.5px; font-weight: 700; color: #64748B; border: none;")
        self.bpv_code = QLabel("STR-A-1-A-1")
        self.bpv_code.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.bpv_code.setStyleSheet("font-size: 20px; font-weight: 800; color: #0F172A; border: none;")
        self.bpv_sub = QLabel("Aisle A · Rack 1 · Shelf A · Bin 1")
        self.bpv_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.bpv_sub.setStyleSheet("font-size: 11px; font-weight: 600; color: #334155; border: none;")
        self.bpv_bars = _BarcodeBarsWidget(44)
        for w in (self.bpv_store, self.bpv_code, self.bpv_sub, self.bpv_bars):
            bpl.addWidget(w)
        rl.addWidget(bpv)

        rl.addStretch()
        bin_btn_pad = QVBoxLayout()
        bin_btn_pad.setContentsMargins(18, 4, 18, 0)
        self.bin_print_btn = make_btn("Print Selected Bin Labels (0)", "SuccessBtn", self._print_selected_bins, icon_name="printer")
        self.bin_print_btn.setMinimumHeight(42)
        self.bin_print_btn.setEnabled(False)
        bin_btn_pad.addWidget(self.bin_print_btn)
        right_outer.addLayout(bin_btn_pad)

        splitter.addWidget(right_card)
        splitter.setStretchFactor(0, 7)
        splitter.setStretchFactor(1, 5)
        splitter.setSizes([760, 480])
        tl.addWidget(splitter, 1)
        return tab

    # ── TAB 2: Apparel / Clothing Hang-Tags & Wash-Care Studio ───────────────
    def _build_apparel_tab(self) -> QWidget:
        tab = QWidget()
        tl = QHBoxLayout(tab)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.setSpacing(0)

        # LEFT: Scrollable Customizer Form
        left_sc = QScrollArea()
        left_sc.setWidgetResizable(True)
        left_sc.setFrameShape(QFrame.Shape.NoFrame)
        left_sc.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        lb_w = QWidget()
        ll = QVBoxLayout(lb_w)
        ll.setContentsMargins(8, 6, 12, 10)
        ll.setSpacing(10)
        left_sc.setWidget(lb_w)

        title = QLabel("Clothing, Boutique & Footwear Tag Designer")
        title.setStyleSheet("font-size: 14px; font-weight: 600; color: #EEF2F6;")
        ll.addWidget(title)

        form = QFormLayout()
        form.setSpacing(9)

        self.ap_layout_cb = QComboBox()
        self.ap_layout_cb.addItem("Garment Hang-Tag — 50×75 mm (Size Grid + QR + MRP)", ("hangtag", 50, 75))
        self.ap_layout_cb.addItem("Minimal Boutique Tag — 38×50 mm", ("boutique", 38, 50))
        self.ap_layout_cb.addItem("Wash-Care / Fabric Ribbon — 40×60 mm", ("washcare", 40, 60))
        form.addRow("Tag Layout:", self.ap_layout_cb)

        self.ap_pick_cb = QComboBox()
        self.ap_pick_cb.addItem("— Pick from store products (optional) —", None)
        self.ap_pick_cb.currentIndexChanged.connect(self._on_apparel_product_picked)
        form.addRow("Quick Fill Product:", self.ap_pick_cb)

        self.ap_store_in = QLineEdit(load_config().get("receipt_header") or "My Retail Store")
        self.ap_name_in = QLineEdit("Slim Fit Cotton Shirt")
        self.ap_style_in = QLineEdit("ART-2026-S1")
        self.ap_color_in = QLineEdit("Grey")
        self.ap_size_cb = QComboBox()
        self.ap_size_cb.setEditable(True)
        self.ap_size_cb.addItems(["XS", "S", "M", "L", "XL", "XXL", "28", "30", "32", "34", "36", "FREE"])
        self.ap_size_cb.setCurrentText("M")
        self.ap_barcode_in = QLineEdit("8905011502814")
        self.ap_mrp_in = QLineEdit("799")
        self.ap_net_in = QLineEdit("1 N")
        self.ap_fabric_in = QLineEdit("100% Combed Cotton")
        self.ap_wash_in = QLineEdit("Cold wash · Do not bleach · Do not iron on print")
        self.ap_copies_spin = QSpinBox()
        self.ap_copies_spin.setRange(1, 500)
        self.ap_copies_spin.setValue(4)

        form.addRow("Store / Brand Name:", self.ap_store_in)
        form.addRow("Item Name:", self.ap_name_in)
        form.addRow("Style / Article Code:", self.ap_style_in)
        sc_row = QHBoxLayout()
        sc_row.addWidget(self.ap_size_cb, 1)
        sc_row.addWidget(QLabel("Color:"))
        sc_row.addWidget(self.ap_color_in, 1)
        form.addRow("Size / Color:", sc_row)
        bm_row = QHBoxLayout()
        bm_row.addWidget(self.ap_barcode_in, 2)
        bm_row.addWidget(QLabel("MRP ₹:"))
        bm_row.addWidget(self.ap_mrp_in, 1)
        form.addRow("Barcode / MRP:", bm_row)
        nc_row = QHBoxLayout()
        nc_row.addWidget(self.ap_net_in, 1)
        nc_row.addWidget(QLabel("Copies:"))
        nc_row.addWidget(self.ap_copies_spin, 1)
        form.addRow("Net Qty / Copies:", nc_row)
        form.addRow("Fabric:", self.ap_fabric_in)
        form.addRow("Wash Care:", self.ap_wash_in)
        ll.addLayout(form)

        # Toggle Checkboxes
        self.ap_show_sizes = QCheckBox("Show S | M | L | XL size grid"); self.ap_show_sizes.setChecked(True)
        self.ap_show_qr = QCheckBox("Show QR code beside barcode"); self.ap_show_qr.setChecked(True)
        self.ap_show_style = QCheckBox("Show style code && color"); self.ap_show_style.setChecked(True)
        self.ap_show_net = QCheckBox("Show net quantity (1 N)"); self.ap_show_net.setChecked(True)
        self.ap_show_tax = QCheckBox('Show "(Incl. of all taxes)"'); self.ap_show_tax.setChecked(True)
        self.ap_show_wash = QCheckBox("Include fabric && wash care"); self.ap_show_wash.setChecked(False)
        tg_l = QVBoxLayout()
        tg_l.setSpacing(4)
        for row_cbs in (
            (self.ap_show_sizes, self.ap_show_qr),
            (self.ap_show_style, self.ap_show_net),
            (self.ap_show_tax, self.ap_show_wash),
        ):
            r_h = QHBoxLayout()
            r_h.addWidget(row_cbs[0], 1)
            r_h.addWidget(row_cbs[1], 1)
            tg_l.addLayout(r_h)
        ll.addLayout(tg_l)
        ll.addStretch()

        tl.addWidget(left_sc, 6)

        ap_div = QFrame()
        ap_div.setObjectName("HairlineV")
        tl.addWidget(ap_div)

        # RIGHT: Live Tag Preview + Thermal & A4 PDF Print Actions
        right = QFrame()
        right.setObjectName("FlatPaneAlt")
        right.setMinimumWidth(320)
        right.setMaximumWidth(400)
        rl = QVBoxLayout(right)
        rl.setContentsMargins(16, 16, 16, 16)
        rl.setSpacing(10)
        pv_hdr = QLabel("Live Hang-Tag Preview")
        pv_hdr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pv_hdr.setStyleSheet("font-size: 13px; font-weight: 600; color: #A6B0BF;")
        rl.addWidget(pv_hdr)
        self.ap_preview = _ApparelTagPreviewWidget()
        rl.addWidget(self.ap_preview, 1)

        self.ap_print_btn = make_btn("Print to Label Printer", "PrimaryBtn", self._print_apparel_thermal, icon_name="printer")
        self.ap_print_btn.setMinimumHeight(40)
        rl.addWidget(self.ap_print_btn)
        self.ap_sizerun_btn = make_btn("Size-Run Batch (S/M/L/XL)…", "SuccessBtn", self._print_apparel_size_run, icon_name="barcode")
        self.ap_sizerun_btn.setMinimumHeight(36)
        rl.addWidget(self.ap_sizerun_btn)
        self.ap_pdf_btn = make_btn("Save A4 Cut-Sheet PDF…", "", self._export_apparel_a4_pdf, icon_name="receipt")
        self.ap_pdf_btn.setMinimumHeight(36)
        rl.addWidget(self.ap_pdf_btn)
        tl.addWidget(right, 4)

        for w in (
            self.ap_store_in, self.ap_name_in, self.ap_style_in, self.ap_color_in,
            self.ap_barcode_in, self.ap_mrp_in, self.ap_net_in, self.ap_fabric_in, self.ap_wash_in,
        ):
            w.textChanged.connect(self._update_apparel_preview)
        self.ap_layout_cb.currentIndexChanged.connect(self._update_apparel_preview)
        self.ap_size_cb.currentTextChanged.connect(self._update_apparel_preview)
        for cb in (self.ap_show_sizes, self.ap_show_qr, self.ap_show_style, self.ap_show_net, self.ap_show_tax, self.ap_show_wash):
            cb.toggled.connect(self._update_apparel_preview)
        self._update_apparel_preview()
        return tab

    def _current_apparel_tag(self) -> dict:
        lay_data = self.ap_layout_cb.currentData() or ("hangtag", 50, 75)
        return {
            "layout": lay_data[0],
            "width_mm": lay_data[1],
            "height_mm": lay_data[2],
            "store_name": self.ap_store_in.text().strip() or "Store",
            "name": self.ap_name_in.text().strip() or "Garment Item",
            "style_code": self.ap_style_in.text().strip(),
            "color": self.ap_color_in.text().strip(),
            "size": self.ap_size_cb.currentText().strip().upper() or "M",
            "barcode": self.ap_barcode_in.text().strip() or "8905011502814",
            "mrp": self.ap_mrp_in.text().strip(),
            "net_qty": self.ap_net_in.text().strip() or "1 N",
            "fabric": self.ap_fabric_in.text().strip(),
            "wash_care": self.ap_wash_in.text().strip(),
            "copies": int(self.ap_copies_spin.value()),
            "show_size_grid": self.ap_show_sizes.isChecked(),
            "show_qr": self.ap_show_qr.isChecked(),
            "show_style_color": self.ap_show_style.isChecked(),
            "show_net_qty": self.ap_show_net.isChecked(),
            "show_tax_note": self.ap_show_tax.isChecked(),
            "show_wash_care": self.ap_show_wash.isChecked(),
        }

    def _update_apparel_preview(self):
        if hasattr(self, "ap_preview"):
            self.ap_preview.set_tag(self._current_apparel_tag())

    def _on_apparel_product_picked(self):
        it = self.ap_pick_cb.currentData()
        if not isinstance(it, dict):
            return
        self.ap_name_in.setText(str(it.get("name") or ""))
        self.ap_barcode_in.setText(str(it.get("barcode") or it.get("sku") or ""))
        self.ap_mrp_in.setText(f"{float(it.get('mrp') or it.get('selling_price') or 0):g}")
        if it.get("sku") and it.get("sku") != it.get("barcode"):
            self.ap_style_in.setText(str(it.get("sku")))

    def _print_apparel_thermal(self):
        tag = self._current_apparel_tag()
        printer = self._resolved_printer()
        proto = str(self.proto_cb.currentData() or "auto")
        run_async(
            lambda: print_apparel_hangtag(
                tag,
                printer_name=printer,
                protocol=proto,
                width_mm=int(tag["width_mm"]),
                height_mm=int(tag["height_mm"]),
            ),
            on_success=lambda res: show_info(self, "Hang-Tag Printed", res[1]) if res[0] else show_error(self, "Print Failed", res[1]),
            on_error=lambda m: show_error(self, "Print Error", m),
        )

    def _print_apparel_size_run(self):
        """Batch-print a full garment size run (e.g. S:4, M:8, L:8, XL:6) in one job."""
        from ..widgets.common import prompt_text
        raw, ok = prompt_text(
            self,
            "Apparel Size-Run Batch Print",
            "Enter size quantities separated by commas (e.g. S:4, M:8, L:8, XL:6):",
            text="S:2, M:4, L:4, XL:2",
        )
        if not ok or not raw.strip():
            return
        jobs = []
        base_tag = self._current_apparel_tag()
        for part in raw.split(","):
            if ":" not in part:
                continue
            sz, cnt_s = part.split(":", 1)
            sz = sz.strip().upper()
            try:
                cnt = max(0, int(cnt_s.strip()))
            except ValueError:
                continue
            if sz and cnt > 0:
                t = dict(base_tag)
                t["size"] = sz
                t["copies"] = cnt
                jobs.append(t)
        if not jobs:
            show_error(self, "Invalid Format", "Use format like: S:4, M:8, L:8, XL:6")
            return
        printer = self._resolved_printer()
        proto = str(self.proto_cb.currentData() or "auto")

        def _do_batch():
            total_printed = 0
            for t in jobs:
                ok_p, msg = print_apparel_hangtag(t, printer_name=printer, protocol=proto, width_mm=int(t["width_mm"]), height_mm=int(t["height_mm"]))
                if not ok_p:
                    raise RuntimeError(f"Size {t['size']}: {msg}")
                total_printed += int(t["copies"])
            return total_printed

        run_async(
            _do_batch,
            on_success=lambda n: show_info(self, "Size-Run Printed", f"Sent {n} hang-tag(s) across {len(jobs)} size(s) to printer."),
            on_error=lambda m: show_error(self, "Size-Run Print Failed", m),
        )

    def _save_custom_template(self):
        from ..widgets.common import prompt_text
        name, ok = prompt_text(self, "Save Custom Label Template", "Template name (e.g. Ring Dumbbell 72x10, Diwali Shelf Talker):")
        if not ok or not name.strip():
            return
        tname = name.strip()
        tpl = {
            "name": tname,
            "width_mm": int(self.w_spin.value()) if hasattr(self, "w_spin") else 50,
            "height_mm": int(self.h_spin.value()) if hasattr(self, "h_spin") else 25,
            "gap_mm": int(self.gap_spin.value()) if hasattr(self, "gap_spin") else 2,
            "columns": int(self.cols_cb.currentData() or 1) if hasattr(self, "cols_cb") else 1,
            "dpi": int(self.dpi_cb.currentData() or 203) if hasattr(self, "dpi_cb") else 203,
            "darkness": int(self.dark_spin.value()) if hasattr(self, "dark_spin") else 10,
            "offset_x_mm": int(self.ox_spin.value()) if hasattr(self, "ox_spin") else 0,
            "offset_y_mm": int(self.oy_spin.value()) if hasattr(self, "oy_spin") else 0,
            "media_sensor": str(self.sensor_cb.currentData() or "gap") if hasattr(self, "sensor_cb") else "gap",
            "preset_key": str(self.tpl_cb.currentData() or "") if hasattr(self, "tpl_cb") else "",
        }
        cfg = load_config()
        saved = dict(cfg.get("label_templates") or {})
        saved[tname] = tpl
        save_config({"label_templates": saved})
        # Also mirror into Store.terminal_config["label_templates"] (ZERO DB migration!)
        sid = cfg.get("active_store_id")
        if sid:
            store_raw = dict(cfg.get("active_store") or {})
            tcfg = dict(store_raw.get("terminal_config") or {})
            tcfg["label_templates"] = saved
            run_async(api.patch, on_success=lambda _: None, on_error=lambda _: None, path=f"/admin/stores/{sid}/", json_body={"terminal_config": tcfg})
        show_info(self, "Template Saved", f"Custom label template '{tname}' saved for this store.")

    def _load_custom_template(self):
        from PySide6.QtWidgets import QInputDialog
        cfg = load_config()
        saved = dict(cfg.get("label_templates") or {})
        store_tpls = ((cfg.get("active_store") or {}).get("terminal_config") or {}).get("label_templates") or {}
        if isinstance(store_tpls, dict):
            saved.update(store_tpls)
        if not saved:
            show_info(self, "No Saved Templates", "No custom label templates saved yet. Configure size/calibration and click 'Save Template…'.")
            return
        names = sorted(saved.keys())
        choice, ok = QInputDialog.getItem(self, "Load Custom Label Template", "Select template:", names, 0, False)
        if not ok or choice not in saved:
            return
        tpl = saved[choice]
        if hasattr(self, "w_spin"):
            self.w_spin.setValue(int(tpl.get("width_mm") or 50))
        if hasattr(self, "h_spin"):
            self.h_spin.setValue(int(tpl.get("height_mm") or 25))
        if hasattr(self, "gap_spin"):
            self.gap_spin.setValue(int(tpl.get("gap_mm") or 2))
        if hasattr(self, "dpi_cb"):
            di = self.dpi_cb.findData(int(tpl.get("dpi") or 203))
            if di >= 0:
                self.dpi_cb.setCurrentIndex(di)
        if hasattr(self, "dark_spin"):
            self.dark_spin.setValue(int(tpl.get("darkness") or 10))
        if hasattr(self, "ox_spin"):
            self.ox_spin.setValue(int(tpl.get("offset_x_mm") or 0))
        if hasattr(self, "oy_spin"):
            self.oy_spin.setValue(int(tpl.get("offset_y_mm") or 0))
        show_info(self, "Template Applied", f"Loaded template '{choice}' ({tpl.get('width_mm')}×{tpl.get('height_mm')} mm, {tpl.get('dpi')} DPI).")

    def _print_alignment_ruler(self):
        """Print a 1-label calibration alignment grid with border & offset markers to dial in X/Y mm."""
        w = int(self.w_spin.value()) if hasattr(self, "w_spin") else 50
        h = int(self.h_spin.value()) if hasattr(self, "h_spin") else 25
        ox = int(self.ox_spin.value()) if hasattr(self, "ox_spin") else 0
        oy = int(self.oy_spin.value()) if hasattr(self, "oy_spin") else 0
        dpi = int(self.dpi_cb.currentData() or 203) if hasattr(self, "dpi_cb") else 203
        dark = int(self.dark_spin.value()) if hasattr(self, "dark_spin") else 10
        sensor = str(self.sensor_cb.currentData() or "gap") if hasattr(self, "sensor_cb") else "gap"
        printer = self._resolved_printer()
        proto = str(self.proto_cb.currentData() or "auto")
        sample = [{
            "name": f"ALIGN {w}x{h}mm X:{ox:+d} Y:{oy:+d}",
            "barcode": "123456789012",
            "sku": f"{dpi}DPI/{sensor.upper()}",
            "mrp": 0,
            "selling_price": 0,
            "copies": 1,
        }]
        run_async(
            lambda: print_barcode_labels(
                sample,
                printer_name=printer,
                protocol=proto,
                width_mm=w,
                height_mm=h,
                dpi=dpi,
                offset_x_mm=ox,
                offset_y_mm=oy,
                darkness=dark,
                media_sensor=sensor,
            ),
            on_success=lambda r: show_info(self, "Alignment Ruler Sent", r[1]) if r[0] else show_error(self, "Print Failed", r[1]),
            on_error=lambda m: show_error(self, "Print Error", m),
        )

    def _export_apparel_a4_pdf(self):
        tag = self._current_apparel_tag()
        path, _ = QFileDialog.getSaveFileName(self, "Save A4 Hang-Tag Sheet PDF", f"hangtags_{tag['style_code'] or 'sheet'}.pdf", "PDF Files (*.pdf)")
        if not path:
            return
        try:
            from PySide6.QtPrintSupport import QPrinter
            printer = QPrinter(QPrinter.PrinterMode.HighResolution)
            printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
            printer.setOutputFileName(path)
            printer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
            printer.setPageOrientation(QPageLayout.Orientation.Portrait)
            p = QPainter(printer)
            page = printer.pageRect(QPrinter.Unit.DevicePixel)
            dpi_x = page.width() / 210.0  # A4 mm
            dpi_y = page.height() / 297.0
            tw = tag["width_mm"] * dpi_x
            th = tag["height_mm"] * dpi_y
            gap_x = 5.0 * dpi_x
            gap_y = 6.0 * dpi_y
            margin_x = 10.0 * dpi_x
            margin_y = 10.0 * dpi_y
            cols = max(1, int((page.width() - 2 * margin_x + gap_x) // (tw + gap_x)))
            rows = max(1, int((page.height() - 2 * margin_y + gap_y) // (th + gap_y)))
            per_page = cols * rows
            copies = max(1, int(tag["copies"]))
            for idx in range(copies):
                if idx > 0 and idx % per_page == 0:
                    printer.newPage()
                slot = idx % per_page
                r, c = divmod(slot, cols)
                rect = QRectF(margin_x + c * (tw + gap_x), margin_y + r * (th + gap_y), tw, th)
                _render_apparel_tag_painter(p, rect, tag, draw_hole=False)
            p.end()
            show_info(self, "A4 PDF Ready", f"Saved {copies} hang-tag(s) to:\n{path}")
        except Exception as exc:
            show_error(self, "PDF Export Error", str(exc))

    # ── TAB 3 (Shortcut): Pre-Packed Loose Weight Stickers (Prefix 20 EAN-13) ──
    def _build_loose_tab(self) -> QWidget:
        tab = QWidget()
        tl = QVBoxLayout(tab)
        tl.setContentsMargins(10, 10, 10, 10)
        tl.setSpacing(8)

        bar = QHBoxLayout()
        self._loose_search_timer = QTimer(self)
        self._loose_search_timer.setSingleShot(True)
        self._loose_search_timer.setInterval(120)
        self._loose_search_timer.timeout.connect(self._render_loose)
        self.loose_search_in = QLineEdit()
        self.loose_search_in.setPlaceholderText("Search loose items by name, PLU code, GTIN, SKU, category, or brand…")
        self.loose_search_in.textChanged.connect(lambda _: self._loose_search_timer.start())
        bar.addWidget(self.loose_search_in, 1)
        bar.addWidget(make_btn("Print Weight Sticker (20…)", "PrimaryBtn", self._open_loose_sticker, icon_name="barcode"))
        tl.addLayout(bar)

        self.loose_hint_lbl = QLabel("Double-click any loose item to preview & print its pre-packed weight barcode (10g → 1kg / pcs).")
        self.loose_hint_lbl.setStyleSheet("font-size: 11.5px; color: #4ADE80; font-weight: 500;")
        tl.addWidget(self.loose_hint_lbl)

        self.loose_tbl = make_table(
            ["Item Name", "PLU Code", "Unit", "1-Unit Rate", "Quick Pack Prices (Auto)", "Stock", "Base GTIN"],
            stretch_cols=[0, 4],
        )
        self.loose_tbl.doubleClicked.connect(lambda _: self._open_loose_sticker())
        tl.addWidget(self.loose_tbl, 1)
        return tab

    def _render_loose(self):
        if not hasattr(self, "loose_tbl"):
            return
        q = self.loose_search_in.text().strip().lower()
        rows = []
        for it in self.items:
            if not bool(it.get("is_loose_item")):
                continue
            if not q:
                rows.append(it)
                continue
            plu_s = f"{plu_for_item(it):05d}"
            if (
                q in str(it.get("name") or "").lower()
                or q in str(it.get("barcode") or "").lower()
                or q in str(it.get("sku") or "").lower()
                or q in plu_s
                or q in str(it.get("category_name") or "").lower()
                or q in str(it.get("brand_name") or "").lower()
            ):
                rows.append(it)
        self.loose_tbl.setUpdatesEnabled(False)
        try:
            self.loose_tbl.setRowCount(len(rows))
            for i, it in enumerate(rows):
                unit = str(it.get("unit") or "kg")
                rate = float(it.get("selling_price") or it.get("mrp") or 0)
                plu = plu_for_item(it)
                pack_str = " · ".join(f"{lbl} {fmt_inr(rate * qv, 0)}" for lbl, qv in get_presets_for_unit(unit))
                set_cell(self.loose_tbl, i, 0, it.get("name") or "—", bold=True, user_data=it)
                set_cell(self.loose_tbl, i, 1, f"{plu:05d}", bold=True, color="#60A5FA")
                set_cell(self.loose_tbl, i, 2, unit)
                set_cell(self.loose_tbl, i, 3, f"{fmt_inr(rate)} / {unit}", align_right=True, bold=True)
                set_cell(self.loose_tbl, i, 4, pack_str)
                set_cell(self.loose_tbl, i, 5, f"{float(it.get('stock_quantity') or 0):g} {unit}", align_right=True)
                set_cell(self.loose_tbl, i, 6, it.get("barcode") or "—")
        finally:
            self.loose_tbl.setUpdatesEnabled(True)

    def _open_loose_sticker(self):
        row = self.loose_tbl.currentRow()
        if row < 0:
            show_info(self, "Select Loose Item", "Select a loose item row first to preview & print a weight barcode sticker.")
            return
        it = self.loose_tbl.item(row, 0).data(Qt.ItemDataRole.UserRole)
        if it:
            from .products import WeightStickerDialog
            WeightStickerDialog(self, it).exec()

    # ── Lifecycle & Loading ──────────────────────────────────────────────────
    def on_show(self):
        def _apply_printers(catalog):
            cfg = load_config()
            saved = cfg.get("label_printer_name") or cfg.get("printer_name") or ""
            for cb in (self.printer_cb, self.bin_printer_cb):
                prev = cb.currentText() or saved
                cb.clear()
                for entry in (catalog or []):
                    cb.addItem(entry.get("display") or entry.get("target") or "", entry.get("target"))
                if prev:
                    matched = False
                    for idx in range(cb.count()):
                        if cb.itemData(idx) == prev or cb.itemText(idx) == prev:
                            cb.setCurrentIndex(idx)
                            matched = True
                            break
                    if not matched:
                        cb.setCurrentText(prev)

        run_async(discover_printers, on_success=_apply_printers, on_error=lambda _: None)

        sid = load_config().get("active_store_id")
        params = {"page_size": 300}
        if sid:
            params["store"] = sid
            run_async(api.get, on_success=self._on_store_loaded, on_error=lambda _: None, path=f"/admin/stores/{sid}/")
        run_async(api.get, on_success=self._on_products_loaded, on_error=lambda m: show_error(self, "Products Load Error", m), path="/pos/items/", params=params)
        run_async(api.get, on_success=self._on_cats_loaded, on_error=lambda _: None, path="/admin/categories/")
        run_async(api.get, on_success=self._on_brands_loaded, on_error=lambda _: None, path="/admin/brands/")
        self.search_in.setFocus()

    def _on_store_loaded(self, data):
        if not isinstance(data, dict):
            return
        persist_store_features_locally(data)
        self._apply_feature_flags(data)
        if self._bin_enabled:
            self._load_bins()

    def _load_bins(self):
        sid = load_config().get("active_store_id")
        params = {"page_size": 500}
        if sid:
            params["store"] = sid
        run_async(api.get, on_success=self._on_bins_loaded, on_error=lambda m: show_error(self, "Bins Load Error", m), path="/admin/locations/", params=params)

    def _on_products_loaded(self, data):
        self.items = unwrap_list(data)
        self._render_products()
        self._render_loose()
        if hasattr(self, "ap_pick_cb"):
            self.ap_pick_cb.blockSignals(True)
            self.ap_pick_cb.clear()
            self.ap_pick_cb.addItem("— Pick from store products (optional) —", None)
            for it in self.items[:200]:
                self.ap_pick_cb.addItem(f"{it.get('name')}  ({it.get('barcode') or it.get('sku') or '—'})", it)
            self.ap_pick_cb.blockSignals(False)

    def _on_cats_loaded(self, data):
        self.categories = unwrap_list(data)
        prev = self.cat_filter.currentData()
        self.cat_filter.blockSignals(True)
        self.cat_filter.clear()
        self.cat_filter.addItem("All Categories", None)
        for c in self.categories:
            self.cat_filter.addItem(str(c.get("name") or ""), c.get("name"))
        if prev:
            idx = self.cat_filter.findData(prev)
            if idx >= 0:
                self.cat_filter.setCurrentIndex(idx)
        self.cat_filter.blockSignals(False)

    def _on_brands_loaded(self, data):
        self.brands = unwrap_list(data)
        prev = self.brand_filter.currentData()
        self.brand_filter.blockSignals(True)
        self.brand_filter.clear()
        self.brand_filter.addItem("All Brands", None)
        for b in self.brands:
            self.brand_filter.addItem(str(b.get("name") or ""), b.get("name"))
        if prev:
            idx = self.brand_filter.findData(prev)
            if idx >= 0:
                self.brand_filter.setCurrentIndex(idx)
        self.brand_filter.blockSignals(False)

    def _on_bins_loaded(self, data):
        self.bins = unwrap_list(data)
        aisles = sorted({str(b.get("aisle") or "") for b in self.bins if b.get("aisle")})
        prev = self.zone_filter.currentData()
        self.zone_filter.blockSignals(True)
        self.zone_filter.clear()
        self.zone_filter.addItem("All Aisles", None)
        for a in aisles:
            self.zone_filter.addItem(f"Aisle {a}", a)
        if prev:
            idx = self.zone_filter.findData(prev)
            if idx >= 0:
                self.zone_filter.setCurrentIndex(idx)
        self.zone_filter.blockSignals(False)
        self._render_bins()

    # ── Product Table + Multi-Select Bulk Print ──────────────────────────────
    def _filtered_products(self) -> list[dict]:
        q = self.search_in.text().strip().lower()
        cf = self.cat_filter.currentData()
        bf = self.brand_filter.currentData()
        out = []
        for it in self.items:
            if cf and str(it.get("category_name") or "") != cf:
                continue
            if bf and str(it.get("brand_name") or "") != bf:
                continue
            if q:
                blob = " ".join([
                    str(it.get("name") or ""),
                    str(it.get("barcode") or ""),
                    str(it.get("sku") or ""),
                    " ".join(str(g) for g in (it.get("extra_gtins") or [])),
                    str(it.get("category_name") or ""),
                    str(it.get("brand_name") or ""),
                    str(it.get("search_keywords") or ""),
                ]).lower()
                if q not in blob:
                    continue
            out.append(it)
        return out

    def _render_products(self):
        rows = self._filtered_products()
        self._rendering_prod = True
        self.prod_tbl.setUpdatesEnabled(False)
        try:
            self.prod_tbl.setRowCount(len(rows))
            for i, it in enumerate(rows):
                iid = int(it.get("id") or i)
                chk = QTableWidgetItem()
                chk.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsSelectable)
                chk.setCheckState(Qt.CheckState.Checked if iid in self._prod_checked else Qt.CheckState.Unchecked)
                chk.setData(Qt.ItemDataRole.UserRole, iid)
                self.prod_tbl.setItem(i, 0, chk)

                c_name = set_cell(self.prod_tbl, i, 1, it.get("name") or "—", bold=True, user_data=it)
                c_gtin = set_cell(self.prod_tbl, i, 2, it.get("barcode") or "—")
                c_cat = set_cell(self.prod_tbl, i, 3, it.get("category_name") or "—")
                c_mrp = set_cell(self.prod_tbl, i, 4, fmt_inr(it.get("mrp") or 0), align_right=True)
                stock_val = float(it.get("stock_quantity") or 0)
                c_stk = set_cell(self.prod_tbl, i, 5, f"{stock_val:g}", align_right=True)
                for cell in (c_name, c_gtin, c_cat, c_mrp, c_stk):
                    cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)

                copies = max(1, int(self._prod_copies.get(iid, 1)))
                q_item = QTableWidgetItem(str(copies))
                q_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                q_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsEditable | Qt.ItemFlag.ItemIsSelectable)
                q_item.setData(Qt.ItemDataRole.UserRole, iid)
                self.prod_tbl.setItem(i, 6, q_item)
        finally:
            self.prod_tbl.setUpdatesEnabled(True)
            self._rendering_prod = False
        self._update_prod_summary()

    def _on_prod_item_changed(self, item: QTableWidgetItem):
        if self._rendering_prod:
            return
        iid = item.data(Qt.ItemDataRole.UserRole)
        if iid is None:
            return
        if item.column() == 0:
            if item.checkState() == Qt.CheckState.Checked:
                self._prod_checked.add(int(iid))
            else:
                self._prod_checked.discard(int(iid))
            self._update_prod_summary()
        elif item.column() == 6:
            try:
                val = max(1, min(500, int(float(item.text().strip() or 1))))
            except ValueError:
                val = 1
            self._prod_copies[int(iid)] = val
            self._rendering_prod = True
            item.setText(str(val))
            self._rendering_prod = False
            self._update_prod_summary()

    def _prod_select_all(self):
        for it in self._filtered_products():
            self._prod_checked.add(int(it["id"]))
        self._render_products()

    def _prod_clear_sel(self):
        self._prod_checked.clear()
        self._render_products()

    def _apply_batch_qty(self):
        qty = int(self.batch_qty_spin.value())
        targets = self._prod_checked or {int(it["id"]) for it in self._filtered_products()}
        for iid in targets:
            self._prod_copies[iid] = qty
        self._render_products()

    def _match_stock_qty(self):
        for it in self.items:
            iid = int(it["id"])
            if not self._prod_checked or iid in self._prod_checked:
                st = max(1, min(500, int(round(float(it.get("stock_quantity") or 0)))))
                self._prod_copies[iid] = st
        self._render_products()

    def _update_prod_summary(self):
        sel_items = [it for it in self.items if int(it["id"]) in self._prod_checked]
        total_stickers = sum(max(1, int(self._prod_copies.get(int(it["id"]), 1))) for it in sel_items)
        self.prod_summary_lbl.setText(f"Selected: {len(sel_items)} product(s) · {total_stickers} sticker(s) total")
        self.bulk_print_btn.setText(f"Print Selected Bulk ({total_stickers} stickers)")
        self.bulk_print_btn.setEnabled(len(sel_items) > 0)

    def _on_scan_pick(self):
        if self.prod_tbl.rowCount() > 0:
            self.prod_tbl.selectRow(0)
            it = self.prod_tbl.item(0, 1).data(Qt.ItemDataRole.UserRole)
            if isinstance(it, dict):
                self._prod_checked.add(int(it["id"]))
                self._render_products()
                self._on_row_selected()

    def _on_row_selected(self):
        row = self.prod_tbl.currentRow()
        if row < 0:
            return
        it_cell = self.prod_tbl.item(row, 1)
        if not it_cell:
            return
        it = it_cell.data(Qt.ItemDataRole.UserRole)
        if not isinstance(it, dict):
            return
        self.name_in.setText(str(it.get("name") or ""))
        self.code_in.setText(str(it.get("barcode") or ""))
        self.mrp_in.setText(f"{float(it.get('mrp') or it.get('selling_price') or 0):.2f}")
        self.sell_in.setText(f"{float(it.get('selling_price') or it.get('mrp') or 0):.2f}")
        self._selected_preview_item = it
        self._update_preview()

    # ── Templates & Preview ──────────────────────────────────────────────────
    def _on_product_tpl_changed(self):
        data = self.tpl_cb.currentData()
        if not data or data[0] == 0:
            return
        w, h, g, c = data[0], data[1], data[2], data[3]
        self._syncing_tpl = True
        self.w_spin.setValue(w)
        self.h_spin.setValue(h)
        self.gap_spin.setValue(g)
        self.cols_spin.setValue(c)
        self._syncing_tpl = False
        self._update_preview()

    def _on_manual_dim_changed(self):
        if self._syncing_tpl:
            return
        custom_idx = len(PRODUCT_LABEL_TEMPLATES) - 1
        if self.tpl_cb.currentIndex() != custom_idx:
            self.tpl_cb.blockSignals(True)
            self.tpl_cb.setCurrentIndex(custom_idx)
            self.tpl_cb.blockSignals(False)
        self._update_preview()

    def _update_preview(self):
        w, h, cols = self.w_spin.value(), self.h_spin.value(), self.cols_spin.value()
        self.pv_size_badge.setText(f"{w} × {h} mm · {cols}-up")
        # Scale preview aspect cleanly for apparel hang-tags vs wide strips
        ratio = h / max(w, 1)
        if ratio >= 1.25:
            self.preview_box.setMinimumHeight(210)
            self.preview_box.setFixedWidth(185)
        elif w >= 90:
            self.preview_box.setMinimumHeight(110)
            self.preview_box.setFixedWidth(320)
        else:
            self.preview_box.setMinimumHeight(130)
            self.preview_box.setFixedWidth(250)

        self.pv_store.setText((self.store_in.text().strip() or "FINOVAPOS STORE").upper())
        self.pv_name.setText(self.name_in.text().strip() or "Product Name")
        sub = self.subtitle_in.text().strip()
        self.pv_sub.setText(sub)
        self.pv_sub.setVisible(bool(sub))
        code_txt = self.code_in.text().strip() or "8901234567890"
        self.pv_code.setText(code_txt)
        self.pv_bars.set_code(code_txt)
        mrp_txt = self.mrp_in.text().strip() or "0.00"
        sell_txt = self.sell_in.text().strip() or mrp_txt
        if self.show_mrp_cb.isChecked() and self.show_sell_cb.isChecked() and sell_txt != mrp_txt:
            self.pv_price.setText(f"MRP ₹{mrp_txt}  ·  Sale ₹{sell_txt}")
        elif self.show_mrp_cb.isChecked():
            self.pv_price.setText(f"MRP ₹{mrp_txt}")
        elif self.show_sell_cb.isChecked():
            self.pv_price.setText(f"Price ₹{sell_txt}")
        else:
            self.pv_price.setText("")

    def _resolved_printer(self, cb: QComboBox) -> str:
        raw = cb.currentData() if cb.currentData() and cb.currentText() == cb.itemText(cb.currentIndex()) else cb.currentText()
        return extract_printer_target(str(raw or ""))

    def _active_label_type(self) -> str:
        data = self.tpl_cb.currentData()
        if isinstance(data, tuple) and len(data) >= 5:
            return str(data[4] or "standard")
        return "standard"

    def _print_payload(self, labels: list[dict], printer_name: str, protocol: str, w: int, h: int, gap: int, cols: int, ok_title: str):
        store_nm = self.store_in.text().strip()
        dpi_v = int(self.dpi_cb.currentData() or 203) if hasattr(self, "dpi_cb") else 203
        ox_v = int(self.ox_spin.value()) if hasattr(self, "ox_spin") else 0
        oy_v = int(self.oy_spin.value()) if hasattr(self, "oy_spin") else 0
        dk_v = int(self.darkness_spin.value()) if hasattr(self, "darkness_spin") else None
        sn_v = str(self.sensor_cb.currentData() or "gap") if hasattr(self, "sensor_cb") else "gap"

        def do_print():
            return print_barcode_labels(
                labels,
                printer_name=extract_printer_target(printer_name) or None,
                protocol=protocol,
                width_mm=w,
                height_mm=h,
                gap_mm=gap,
                columns=cols,
                store_name=store_nm,
                dpi=dpi_v,
                offset_x_mm=ox_v,
                offset_y_mm=oy_v,
                darkness=dk_v,
                media_sensor=sn_v,
            )

        run_async(
            do_print,
            on_success=lambda res: show_info(self, ok_title, res[1]) if res[0] else show_error(self, "Print Failed", res[1]),
            on_error=lambda m: show_error(self, "Print Error", m),
        )

    def _print_bulk_selected(self):
        sel = [it for it in self.items if int(it["id"]) in self._prod_checked]
        if not sel:
            show_error(self, "Nothing Selected", "Check one or more products to bulk print.")
            return
        sub = self.subtitle_in.text().strip()
        ltype = self._active_label_type()
        cipher_key = self.cipher_word_in.text().strip() or "BLACKHORSE"
        labels = []
        for it in sel:
            code = str(it.get("barcode") or it.get("sku") or "").strip()
            if not code:
                continue
            exp_val = str(it.get("expiry_date") or "")[:10] if self.show_exp_cb.isChecked() else ""
            c_cipher = secret_cost_cipher(it.get("purchase_cost"), cipher_key) if self.show_cipher_cb.isChecked() else ""
            labels.append({
                "label_type": ltype,
                "name": str(it.get("name") or "Product"),
                "barcode": code,
                "sku": str(it.get("sku") or ""),
                "subtitle": sub,
                "expiry": exp_val,
                "cost_cipher": c_cipher,
                "mrp": str(it.get("mrp") or "") if self.show_mrp_cb.isChecked() else "",
                "price": str(it.get("selling_price") or it.get("mrp") or "") if self.show_sell_cb.isChecked() else "",
                "copies": max(1, int(self._prod_copies.get(int(it["id"]), 1))),
            })
        if not labels:
            show_error(self, "Missing GTIN", "Selected products do not have barcode/GTIN values.")
            return
        self._print_payload(
            labels,
            self._resolved_printer(self.printer_cb),
            self.proto_cb.currentText(),
            int(self.w_spin.value()),
            int(self.h_spin.value()),
            int(self.gap_spin.value()),
            int(self.cols_spin.value()),
            f"Bulk Printed ({len(labels)} SKUs)",
        )

    def _print_single_preview(self):
        code = self.code_in.text().strip()
        if not code:
            show_error(self, "Select Product", "Select a registered product (or enter a barcode) first.")
            return
        mrp_val = self.mrp_in.text().strip()
        sell_val = self.sell_in.text().strip() or mrp_val
        prev_it = getattr(self, "_selected_preview_item", None) or {}
        cipher_key = self.cipher_word_in.text().strip() or "BLACKHORSE"
        label = {
            "label_type": self._active_label_type(),
            "name": self.name_in.text().strip() or "Product",
            "barcode": code,
            "subtitle": self.subtitle_in.text().strip(),
            "expiry": str(prev_it.get("expiry_date") or "")[:10] if self.show_exp_cb.isChecked() else "",
            "cost_cipher": secret_cost_cipher(prev_it.get("purchase_cost"), cipher_key) if self.show_cipher_cb.isChecked() else "",
            "mrp": mrp_val if self.show_mrp_cb.isChecked() else "",
            "price": sell_val if self.show_sell_cb.isChecked() else "",
            "copies": int(self.copies_spin.value()),
        }
        self._print_payload(
            [label],
            self._resolved_printer(self.printer_cb),
            self.proto_cb.currentText(),
            int(self.w_spin.value()),
            int(self.h_spin.value()),
            int(self.gap_spin.value()),
            int(self.cols_spin.value()),
            "Label Printed",
        )

    def _print_office_sticker_sheet(self):
        from PySide6.QtPrintSupport import QPrintDialog, QPrinter
        from PySide6.QtWidgets import QFileDialog, QInputDialog
        from ..document_printer import (
            _configure_qprinter,
            list_os_document_printers,
            render_sticker_sheet_to_printer,
        )

        # Build labels from selected bulk items, or fall back to single preview item
        sel = [it for it in self.items if int(it["id"]) in self._prod_checked]
        labels = []
        sub = self.subtitle_in.text().strip()
        if sel:
            for it in sel:
                code = str(it.get("barcode") or it.get("sku") or "").strip()
                if not code:
                    continue
                labels.append({
                    "name": str(it.get("name") or "Product"),
                    "barcode": code,
                    "sku": str(it.get("sku") or ""),
                    "subtitle": sub,
                    "mrp": str(it.get("mrp") or "") if self.show_mrp_cb.isChecked() else "",
                    "price": str(it.get("selling_price") or it.get("mrp") or "") if self.show_sell_cb.isChecked() else "",
                    "copies": max(1, int(self._prod_copies.get(int(it["id"]), 1))),
                })
        else:
            code = self.code_in.text().strip()
            if code:
                mrp_val = self.mrp_in.text().strip()
                labels.append({
                    "name": self.name_in.text().strip() or "Product",
                    "barcode": code,
                    "subtitle": sub,
                    "mrp": mrp_val if self.show_mrp_cb.isChecked() else "",
                    "price": mrp_val if self.show_sell_cb.isChecked() else "",
                    "copies": int(self.copies_spin.value()),
                })
        if not labels:
            show_error(self, "No Stickers", "Select products or enter a barcode first.")
            return

        layout_choice, ok = QInputDialog.getItem(
            self,
            "Office Sticker Sheet Layout",
            "Select sticker sheet density (for Xerox / HP / Canon / Epson / PDF):",
            ["24-up (3 × 8 large stickers)", "40-up (4 × 10 standard)", "65-up (5 × 13 compact)"],
            0,
            False,
        )
        if not ok:
            return
        layout_key = layout_choice.split(" ", 1)[0]
        cfg = load_config()
        paper_sz = str(cfg.get("document_paper_size") or "A4")
        store_nm = self.store_in.text().strip() or str(cfg.get("receipt_header") or "")

        dest_choices = ["Print to Document & Office Printer…", "Save as PDF Sheet…"]
        dest, ok2 = QInputDialog.getItem(self, "Sticker Sheet Destination", "Choose output:", dest_choices, 0, False)
        if not ok2:
            return

        try:
            printer = QPrinter(QPrinter.PrinterMode.HighResolution)
            if dest.startswith("Save"):
                path, _ = QFileDialog.getSaveFileName(self, "Save Sticker Sheet PDF", f"barcode_stickers_{layout_key}.pdf", "PDF Files (*.pdf)")
                if not path:
                    return
                if not path.lower().endswith(".pdf"):
                    path += ".pdf"
                _configure_qprinter(printer, paper_size=paper_sz, pdf_path=path)
                n = render_sticker_sheet_to_printer(labels, printer, layout_mode=layout_key, store_name=store_nm)
                show_info(self, "Sticker Sheet Saved", f"Saved {n} sticker(s) ({layout_key}) to:\n{path}")
            else:
                doc_p = str(cfg.get("a4_printer_name") or "").strip()
                if not doc_p:
                    avail = list_os_document_printers()
                    doc_p = avail[0] if avail else ""
                _configure_qprinter(printer, printer_name=doc_p, paper_size=paper_sz)
                dlg = QPrintDialog(printer, self)
                dlg.setWindowTitle("Print Barcode Sticker Sheet")
                if dlg.exec() == QPrintDialog.DialogCode.Accepted:
                    n = render_sticker_sheet_to_printer(labels, printer, layout_mode=layout_key, store_name=store_nm)
                    show_info(self, "Sticker Sheet Printed", f"Sent {n} sticker(s) ({layout_key}) to '{printer.printerName()}'.")
        except Exception as exc:
            show_error(self, "Sticker Sheet Error", str(exc))

    def _test_label(self):
        p_name = self._resolved_printer(self.printer_cb) or None
        proto = self.proto_cb.currentText()
        w_mm = int(self.w_spin.value())
        h_mm = int(self.h_spin.value())
        store_nm = self.store_in.text().strip()

        def do_test():
            return print_test_label(
                printer_name=p_name,
                protocol=proto,
                width_mm=w_mm,
                height_mm=h_mm,
                store_name=store_nm,
            )

        run_async(
            do_test,
            on_success=lambda res: show_info(self, "Test Label", res[1]) if res[0] else show_error(self, "Test Failed", res[1]),
            on_error=lambda m: show_error(self, "Test Error", m),
        )

    # ── Bins Table, Auto-Generate & Bin Label Printing ───────────────────────
    def _filtered_bins(self) -> list[dict]:
        q = self.bin_search.text().strip().lower()
        zf = self.zone_filter.currentData()
        out = []
        for b in self.bins:
            if zf and str(b.get("aisle") or "") != zf:
                continue
            if q:
                blob = f"{b.get('barcode', '')} {b.get('aisle', '')} {b.get('zone', '')} {b.get('rack', '')} {b.get('shelf', '')}".lower()
                if q not in blob:
                    continue
            out.append(b)
        return out

    def _render_bins(self):
        rows = self._filtered_bins()
        self._rendering_bin = True
        self.bin_tbl.setUpdatesEnabled(False)
        try:
            self.bin_tbl.setRowCount(len(rows))
            for i, b in enumerate(rows):
                bid = int(b.get("id") or i)
                chk = QTableWidgetItem()
                chk.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsSelectable)
                chk.setCheckState(Qt.CheckState.Checked if bid in self._bin_checked else Qt.CheckState.Unchecked)
                chk.setData(Qt.ItemDataRole.UserRole, bid)
                self.bin_tbl.setItem(i, 0, chk)

                for col, val, args in (
                    (1, b.get("barcode") or "—", {"bold": True, "user_data": b}),
                    (2, f"{b.get('aisle') or ''} · {b.get('zone') or ''}", {}),
                    (3, str(b.get("rack") or "—"), {"align_right": True}),
                    (4, str(b.get("shelf") or "—"), {}),
                    (5, str(b.get("bin") or "—"), {"align_right": True}),
                    (6, str(b.get("skus_count") or 0), {"align_right": True}),
                    (7, f"{float(b.get('total_units') or 0):g}", {"align_right": True}),
                ):
                    c = set_cell(self.bin_tbl, i, col, val, **args)
                    c.setFlags(c.flags() & ~Qt.ItemFlag.ItemIsEditable)

                copies = max(1, int(self._bin_copies.get(bid, 1)))
                qi = QTableWidgetItem(str(copies))
                qi.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                qi.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsEditable | Qt.ItemFlag.ItemIsSelectable)
                qi.setData(Qt.ItemDataRole.UserRole, bid)
                self.bin_tbl.setItem(i, 8, qi)
        finally:
            self.bin_tbl.setUpdatesEnabled(True)
            self._rendering_bin = False
        self._update_bin_summary()

    def _on_bin_item_changed(self, item: QTableWidgetItem):
        if self._rendering_bin:
            return
        bid = item.data(Qt.ItemDataRole.UserRole)
        if bid is None:
            return
        if item.column() == 0:
            if item.checkState() == Qt.CheckState.Checked:
                self._bin_checked.add(int(bid))
            else:
                self._bin_checked.discard(int(bid))
            self._update_bin_summary()
        elif item.column() == 8:
            try:
                val = max(1, min(100, int(float(item.text().strip() or 1))))
            except ValueError:
                val = 1
            self._bin_copies[int(bid)] = val
            self._rendering_bin = True
            item.setText(str(val))
            self._rendering_bin = False
            self._update_bin_summary()

    def _bin_select_all(self):
        for b in self._filtered_bins():
            self._bin_checked.add(int(b["id"]))
        self._render_bins()

    def _bin_clear_sel(self):
        self._bin_checked.clear()
        self._render_bins()

    def _update_bin_summary(self):
        sel = [b for b in self.bins if int(b["id"]) in self._bin_checked]
        total = sum(max(1, int(self._bin_copies.get(int(b["id"]), 1))) for b in sel)
        self.bin_summary_lbl.setText(f"Selected: {len(sel)} bin(s) · {total} sticker(s) total")
        self.bin_print_btn.setText(f"Print Selected Bin Labels ({total})")
        self.bin_print_btn.setEnabled(len(sel) > 0)

    def _on_bin_tpl_changed(self):
        data = self.bin_tpl_cb.currentData()
        if not data or data[0] == 0:
            return
        w, h, g, _ = data
        self.bin_w_spin.blockSignals(True); self.bin_h_spin.blockSignals(True); self.bin_gap_spin.blockSignals(True)
        self.bin_w_spin.setValue(w); self.bin_h_spin.setValue(h); self.bin_gap_spin.setValue(g)
        self.bin_w_spin.blockSignals(False); self.bin_h_spin.blockSignals(False); self.bin_gap_spin.blockSignals(False)
        self._update_bin_preview()

    def _update_bin_preview(self):
        row = self.bin_tbl.currentRow()
        b = self.bin_tbl.item(row, 1).data(Qt.ItemDataRole.UserRole) if row >= 0 and self.bin_tbl.item(row, 1) else None
        if isinstance(b, dict):
            bc = str(b.get("barcode") or "BIN")
            self.bpv_code.setText(bc)
            self.bpv_bars.set_code(bc)
            self.bpv_sub.setText(f"Aisle {b.get('aisle') or ''} · Rack {b.get('rack') or ''} · Shelf {b.get('shelf') or ''} · Bin {b.get('bin') or ''}")
        self.bpv_store.setText(f"{(self.store_in.text().strip() or 'FINOVAPOS STORE').upper()}  ·  {self.bin_w_spin.value()}×{self.bin_h_spin.value()} mm")

    def _open_bulk_bin_gen(self):
        dlg = BulkBinGeneratorDialog(self)
        if dlg.exec():
            self._load_bins()

    def _open_single_bin_add(self):
        if AddSingleBinDialog(self).exec():
            self._load_bins()

    def _delete_selected_bin(self):
        row = self.bin_tbl.currentRow()
        if row < 0 or not self.bin_tbl.item(row, 1):
            show_info(self, "Select Bin", "Click a bin row to delete.")
            return
        b = self.bin_tbl.item(row, 1).data(Qt.ItemDataRole.UserRole)
        if not isinstance(b, dict):
            return
        if float(b.get("total_units") or 0) > 0:
            show_error(self, "Cannot Delete", "Bin contains active stock. Move stock out before deleting.")
            return
        if not confirm(self, "Delete Bin", f"Delete empty bin '{b.get('barcode')}'?"):
            return
        run_async(
            api.delete,
            on_success=lambda _: self._load_bins(),
            on_error=lambda m: show_error(self, "Delete Failed", m),
            path=f"/admin/locations/{b['id']}/",
        )

    def _print_selected_bins(self):
        sel = [b for b in self.bins if int(b["id"]) in self._bin_checked]
        if not sel:
            show_error(self, "No Bins Selected", "Check one or more bins to print labels.")
            return
        labels = []
        for b in sel:
            code = str(b.get("barcode") or "").strip()
            if not code:
                continue
            labels.append({
                "label_type": "bin",
                "barcode": code,
                "name": code,
                "subtitle": f"Aisle {b.get('aisle') or ''}  Rack {b.get('rack') or ''}  Shelf {b.get('shelf') or ''}  Bin {b.get('bin') or ''}",
                "copies": max(1, int(self._bin_copies.get(int(b["id"]), 1))),
            })
        self._print_payload(
            labels,
            self._resolved_printer(self.bin_printer_cb),
            self.bin_proto_cb.currentText(),
            int(self.bin_w_spin.value()),
            int(self.bin_h_spin.value()),
            int(self.bin_gap_spin.value()),
            1,
            f"Bin Labels Printed ({len(labels)})",
        )
