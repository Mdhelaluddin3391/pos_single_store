"""Pure native Qt 6 GTIN, Template & Bulk Label Studio + Auto Bin Generator & Bin Label Printing.
Features:
  - Industry label size templates (Grocery 50x25, 2-up, Compact 40x30, Apparel Hang-Tag 50x75,
    Clothing Tag 38x50, Boutique 40x60, Shelf Strip 100x30, Shipping 100x150, Custom)
  - Multi-select Bulk Product Barcode Printing with per-row copy counts, Match Stock Qty, Category/Brand filters
  - Automatic Bulk Bin Creation (/admin/locations/bulk-create/) & Bulk Bin Label Printing (when Bin Tracking ON)
"""
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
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
from ..hardware import list_printers, print_barcode_labels, print_test_label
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

# (label, width_mm, height_mm, gap_mm, columns)
PRODUCT_LABEL_TEMPLATES = [
    ("Grocery Standard — 50×25 mm (1-up)", 50, 25, 2, 1),
    ("Grocery Twin Roll — 50×25 mm (2-up)", 50, 25, 2, 2),
    ("Compact Product — 40×30 mm (1-up)", 40, 30, 2, 1),
    ("Mini / Pharma / Spice — 38×25 mm (2-up)", 38, 25, 2, 2),
    ("Clothing / Apparel Hang-Tag — 50×75 mm", 50, 75, 3, 1),
    ("Garment Price Tag — 38×50 mm (1-up)", 38, 50, 2, 1),
    ("Boutique / Jewelry Tag — 40×60 mm", 40, 60, 3, 1),
    ("Shelf / Rack Strip — 100×30 mm (1-up)", 100, 30, 2, 1),
    ("Shipping / Carton Box — 100×150 mm", 100, 150, 3, 1),
    ("Custom Size", 0, 0, 2, 1),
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
        pattern = [2, 1, 1, 2, 1, 3, 1, 1]
        for ch in self._code[:16]:
            v = ord(ch)
            pattern.extend([1 + (v % 2), 1, 1 + ((v >> 1) % 3), 1])
        pattern.extend([2, 1, 1, 2])
        total_units = sum(pattern)
        w = max(80.0, float(self.width()) - 16.0)
        unit = w / max(1, total_units)
        x = (float(self.width()) - total_units * unit) / 2.0
        h = float(self.height()) - 2.0
        for idx, units in enumerate(pattern):
            bw = units * unit
            if idx % 2 == 0:
                p.drawRect(int(round(x)), 1, max(1, int(round(bw))), int(h))
            x += bw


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
            "Size templates (grocery, apparel tags, shelf & box), bulk multi-product printing & bin location labels",
        )
        actions.addWidget(make_btn("Refresh All", "", self.on_show, icon_name="refresh"))
        actions.addWidget(make_btn("Print Test Label", "", self._test_label))
        root.addLayout(hdr)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        self.tabs.addTab(self._build_products_tab(), "Product Labels (Bulk && Single)")
        self._bins_tab = self._build_bins_tab()
        self.tabs.addTab(self._bins_tab, "Bin && Rack Labels")

        # Hide Bin tab until confirmed ON from store settings
        self.tabs.setTabVisible(self.tabs.indexOf(self._bins_tab), False)

    # ── TAB 1: Product Barcode Labels (Templates + Bulk Multi-Select) ────────
    def _build_products_tab(self) -> QWidget:
        tab = QWidget()
        tl = QVBoxLayout(tab)
        tl.setContentsMargins(8, 8, 8, 8)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(10)

        # LEFT: Search + Filters + Multi-Select Bulk Table
        left_card = QFrame()
        left_card.setObjectName("SurfaceCard")
        ll = QVBoxLayout(left_card)
        ll.setContentsMargins(14, 12, 14, 12)
        ll.setSpacing(8)

        filter_row = QHBoxLayout()
        self.search_in = QLineEdit()
        self.search_in.setMinimumHeight(36)
        self.search_in.setPlaceholderText("Scan GTIN, SKU, or search product name…")
        self.search_in.textChanged.connect(self._render_products)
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
        right_card.setObjectName("SurfaceCard")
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
        right_body.setStyleSheet("background: transparent;")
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
        self.proto_cb.addItems(["auto", "tspl", "zpl", "escpos"])
        form.addRow("Protocol:", self.proto_cb)

        self.tpl_cb = QComboBox()
        for label, w, h, g, c in PRODUCT_LABEL_TEMPLATES:
            self.tpl_cb.addItem(label, (w, h, g, c))
        self.tpl_cb.currentIndexChanged.connect(self._on_product_tpl_changed)
        form.addRow("Size Template:", self.tpl_cb)

        dim_row = QHBoxLayout()
        dim_row.setSpacing(6)
        self.w_spin = QSpinBox(); self.w_spin.setRange(20, 120); self.w_spin.setValue(50); self.w_spin.setSuffix("W")
        self.h_spin = QSpinBox(); self.h_spin.setRange(15, 160); self.h_spin.setValue(25); self.h_spin.setSuffix("H")
        self.gap_spin = QSpinBox(); self.gap_spin.setRange(0, 10); self.gap_spin.setValue(2); self.gap_spin.setSuffix("g")
        self.cols_spin = QSpinBox(); self.cols_spin.setRange(1, 2); self.cols_spin.setValue(1); self.cols_spin.setSuffix("up")
        for w in (self.w_spin, self.h_spin, self.gap_spin, self.cols_spin):
            w.setMinimumWidth(68)
            w.valueChanged.connect(self._on_manual_dim_changed)
            dim_row.addWidget(w, 1)
        form.addRow("Size (mm):", dim_row)

        self.store_in = QLineEdit(load_config().get("receipt_header") or "")
        self.store_in.setPlaceholderText("Store name on sticker")
        form.addRow("Store Name:", self.store_in)

        self.subtitle_in = QLineEdit()
        self.subtitle_in.setPlaceholderText("Optional: Size / Color / Note (e.g. L · Navy)")
        form.addRow("Tag Note:", self.subtitle_in)

        opt_row = QHBoxLayout()
        self.show_mrp_cb = QCheckBox("Show MRP"); self.show_mrp_cb.setChecked(True)
        self.show_sell_cb = QCheckBox("Show Selling Price"); self.show_sell_cb.setChecked(True)
        opt_row.addWidget(self.show_mrp_cb)
        opt_row.addWidget(self.show_sell_cb)
        opt_row.addStretch()
        form.addRow("Price Fields:", opt_row)

        # Single-item quick override
        self.name_in = QLineEdit()
        self.name_in.setPlaceholderText("Click any row for single preview / override")
        self.code_in = QLineEdit()
        self.code_in.setPlaceholderText("Barcode / GTIN value")
        self.mrp_in = QLineEdit()
        self.mrp_in.setPlaceholderText("MRP")
        self.copies_spin = QSpinBox(); self.copies_spin.setRange(1, 500); self.copies_spin.setValue(1)
        form.addRow("Preview Item:", self.name_in)
        form.addRow("Barcode Value:", self.code_in)
        sm_row = QHBoxLayout()
        sm_row.addWidget(self.mrp_in, 1)
        sm_row.addWidget(QLabel("Copies:"))
        sm_row.addWidget(self.copies_spin)
        form.addRow("MRP / Single Qty:", sm_row)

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
        self.pv_store = QLabel(self.store_in.text() or "EXIDASH STORE")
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

        for inp in (self.name_in, self.code_in, self.mrp_in, self.store_in, self.subtitle_in):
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
        tl.setContentsMargins(8, 8, 8, 8)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(10)

        left_card = QFrame()
        left_card.setObjectName("SurfaceCard")
        ll = QVBoxLayout(left_card)
        ll.setContentsMargins(14, 12, 14, 12)
        ll.setSpacing(8)

        top_bar = QHBoxLayout()
        self.bin_search = QLineEdit()
        self.bin_search.setMinimumHeight(36)
        self.bin_search.setPlaceholderText("Search bin barcode, aisle, zone, or rack…")
        self.bin_search.textChanged.connect(self._render_bins)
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
        right_card.setObjectName("SurfaceCard")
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
        right_body.setStyleSheet("background: transparent;")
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
        self.bpv_code = QLabel("BRS-A-1-A-1")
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

    # ── Lifecycle & Loading ──────────────────────────────────────────────────
    def on_show(self):
        printers, default_p = list_printers()
        cur = self.printer_cb.currentText() or load_config().get("label_printer_name") or default_p or ""
        for cb in (self.printer_cb, self.bin_printer_cb):
            prev = cb.currentText() or cur
            cb.clear()
            for p in printers:
                cb.addItem(p)
            if prev:
                cb.setCurrentText(prev)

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
        self._bin_enabled = bool(data.get("bin_tracking_enabled", False))
        self.tabs.setTabVisible(self.tabs.indexOf(self._bins_tab), self._bin_enabled)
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
                ]).lower()
                if q not in blob:
                    continue
            out.append(it)
        return out

    def _render_products(self):
        rows = self._filtered_products()
        self._rendering_prod = True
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
        self._update_preview()

    # ── Templates & Preview ──────────────────────────────────────────────────
    def _on_product_tpl_changed(self):
        data = self.tpl_cb.currentData()
        if not data or data[0] == 0:
            return
        w, h, g, c = data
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

        self.pv_store.setText((self.store_in.text().strip() or "EXIDASH STORE").upper())
        self.pv_name.setText(self.name_in.text().strip() or "Product Name")
        sub = self.subtitle_in.text().strip()
        self.pv_sub.setText(sub)
        self.pv_sub.setVisible(bool(sub))
        code_txt = self.code_in.text().strip() or "8901234567890"
        self.pv_code.setText(code_txt)
        self.pv_bars.set_code(code_txt)
        mrp_txt = self.mrp_in.text().strip() or "0.00"
        if self.show_mrp_cb.isChecked() and self.show_sell_cb.isChecked():
            self.pv_price.setText(f"MRP ₹{mrp_txt}")
        elif self.show_mrp_cb.isChecked():
            self.pv_price.setText(f"MRP ₹{mrp_txt}")
        elif self.show_sell_cb.isChecked():
            self.pv_price.setText(f"Price ₹{mrp_txt}")
        else:
            self.pv_price.setText("")

    def _print_payload(self, labels: list[dict], printer_name: str, protocol: str, w: int, h: int, gap: int, cols: int, ok_title: str):
        def do_print():
            return print_barcode_labels(
                labels,
                printer_name=printer_name or None,
                protocol=protocol,
                width_mm=w,
                height_mm=h,
                gap_mm=gap,
                columns=cols,
                store_name=self.store_in.text().strip(),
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
        labels = []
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
        if not labels:
            show_error(self, "Missing GTIN", "Selected products do not have barcode/GTIN values.")
            return
        self._print_payload(
            labels,
            self.printer_cb.currentText().strip(),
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
        label = {
            "name": self.name_in.text().strip() or "Product",
            "barcode": code,
            "subtitle": self.subtitle_in.text().strip(),
            "mrp": mrp_val if self.show_mrp_cb.isChecked() else "",
            "price": mrp_val if self.show_sell_cb.isChecked() else "",
            "copies": int(self.copies_spin.value()),
        }
        self._print_payload(
            [label],
            self.printer_cb.currentText().strip(),
            self.proto_cb.currentText(),
            int(self.w_spin.value()),
            int(self.h_spin.value()),
            int(self.gap_spin.value()),
            int(self.cols_spin.value()),
            "Label Printed",
        )

    def _test_label(self):
        def do_test():
            return print_test_label(
                printer_name=self.printer_cb.currentText().strip() or None,
                protocol=self.proto_cb.currentText(),
                width_mm=int(self.w_spin.value()),
                height_mm=int(self.h_spin.value()),
                store_name=self.store_in.text().strip(),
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
        self.bpv_store.setText(f"{(self.store_in.text().strip() or 'EXIDASH STORE').upper()}  ·  {self.bin_w_spin.value()}×{self.bin_h_spin.value()} mm")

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
            self.bin_printer_cb.currentText().strip(),
            self.bin_proto_cb.currentText(),
            int(self.bin_w_spin.value()),
            int(self.bin_h_spin.value()),
            int(self.bin_gap_spin.value()),
            1,
            f"Bin Labels Printed ({len(labels)})",
        )
