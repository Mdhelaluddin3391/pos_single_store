"""Enterprise Products, Categories/Brands & Store Pricing (Pure Native Qt 6).
Strict separation of concerns:
  • Tab 1 — Products (Master Data ONLY): Name, Barcode, Category, Brand, Unit, MRP, GST, HSN, Loose, Returnable.
  • Tab 2 — Categories & Brands: Clean CRUD dropdown sources.
  • Tab 3 — Store Pricing: Dedicated live MRP / Cost / Selling Price / Margin editor.
Stock receiving, batches & expiry live in Inventory & GRN (never cluttering Product Master!).
"""
import csv
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..api_client import api
from ..config import fmt_inr, load_config, save_config
from ..feature_flags import (
    get_profile_label,
    persist_store_features_locally,
    resolve_features,
    subscribe_settings_change,
    unsubscribe_settings_change,
)
from ..hardware import lookup_offline_catalog, print_barcode_labels
from ..utils.weight_barcode import (
    build_weight_ean13,
    format_preset_qty,
    get_presets_for_unit,
    is_piece_unit,
    plu_for_item,
)
from ..widgets.common import (
    FreeDialog,
    confirm,
    make_btn,
    make_menu_btn,
    make_page_header,
    make_table,
    prompt_text,
    set_cell,
    show_error,
    show_info,
    unwrap_list,
)
from ..workers import run_async


class ManageGtinsDialog(FreeDialog):
    """Manage multiple GTINs (EAN-13 / EAN-8 / Code 128 / Internal) for a single product."""

    def __init__(self, parent, item: dict):
        super().__init__(parent)
        self.item = item
        self._rows: list[dict] = []
        self.setWindowTitle(f"Manage GTINs — {item.get('name')}")
        self.setFixedWidth(540)
        self.setMinimumHeight(380)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(10)

        info = QLabel(
            f"Primary GTIN: {item.get('barcode') or '—'}   ·   SKU ID: {item.get('sku') or item.get('barcode') or '—'}\n"
            "Add secondary GTINs (multi-pack, new manufacturer barcode, or store sticker). "
            "POS Billing accepts any of these GTINs or the SKU ID."
        )
        info.setWordWrap(True)
        info.setStyleSheet("font-size: 11.5px; color: #94A3B8;")
        lay.addWidget(info)

        add_row = QHBoxLayout()
        add_row.setSpacing(8)
        self.gtin_in = QLineEdit()
        self.gtin_in.setPlaceholderText("Enter or scan extra GTIN (e.g. 8901234567890)")
        self.gtin_type = QComboBox()
        self.gtin_type.addItems(["EAN13", "EAN8", "CODE128", "INTERNAL"])
        add_row.addWidget(self.gtin_in, 1)
        add_row.addWidget(self.gtin_type)
        add_row.addWidget(make_btn("Add GTIN", "PrimaryBtn", self._add_gtin))
        lay.addLayout(add_row)

        self.tbl = make_table(["Secondary GTIN", "Type", "Primary"], stretch_cols=[0], row_height=32)
        lay.addWidget(self.tbl, 1)

        btns = QHBoxLayout()
        btns.addWidget(make_btn("Remove Selected", "DangerBtn", self._remove_selected))
        btns.addStretch()
        btns.addWidget(make_btn("Done", "", self.accept))
        lay.addLayout(btns)

        self._load()

    def _load(self):
        run_async(
            api.get,
            on_success=self._on_loaded,
            on_error=lambda _: None,
            path="/accounting/barcodes/",
            params={"pos_item_id": self.item["id"]},
        )

    def _on_loaded(self, data):
        rows = data.get("barcodes") if isinstance(data, dict) else unwrap_list(data)
        self._rows = rows or []
        self.tbl.setRowCount(len(self._rows))
        for i, r in enumerate(self._rows):
            set_cell(self.tbl, i, 0, r.get("barcode") or "—", bold=True, user_data=r)
            set_cell(self.tbl, i, 1, r.get("barcode_type") or "EAN13")
            set_cell(self.tbl, i, 2, "Yes" if r.get("is_primary") else "No")

    def _add_gtin(self):
        code = self.gtin_in.text().strip()
        if not code:
            show_error(self, "Validation", "Enter a GTIN value.")
            return
        run_async(
            api.post,
            on_success=lambda _: (self.gtin_in.clear(), self._load()),
            on_error=lambda m: show_error(self, "Add GTIN Failed", m),
            path="/accounting/barcodes/",
            json_body={"pos_item_id": self.item["id"], "barcode": code, "barcode_type": self.gtin_type.currentText()},
        )

    def _remove_selected(self):
        r = self.tbl.currentRow()
        if r < 0 or r >= len(self._rows):
            return
        row = self._rows[r]
        run_async(
            api.delete,
            on_success=lambda _: self._load(),
            on_error=lambda m: show_error(self, "Remove Failed", m),
            path=f"/accounting/barcodes/{row['id']}/",
        )


class ProductFormDialog(FreeDialog):
    """Product Master ONLY — Name, Primary GTIN, Editable SKU ID, Category, Brand, MRP, Unit, GST, HSN, Returnable (+ Loose when enabled in Settings)."""
    def __init__(
        self,
        parent,
        item: dict | None = None,
        categories: list[dict] | None = None,
        brands: list[dict] | None = None,
        loose_enabled: bool = False,
        use_categories: bool = True,
        use_brands: bool = True,
    ):
        super().__init__(parent)
        self.item = item
        self._loose_enabled = bool(loose_enabled)
        self._use_categories = bool(use_categories)
        self._use_brands = bool(use_brands)
        self.setWindowTitle("Edit Product Master" if item else "Add New Product Master")
        self.setFixedWidth(640)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)

        d = item or {}

        def _field(label_text: str, widget: QWidget) -> QVBoxLayout:
            col = QVBoxLayout()
            col.setSpacing(4)
            lbl = QLabel(label_text)
            lbl.setStyleSheet("font-size: 11.5px; font-weight: 700; color: #94A3B8;")
            col.addWidget(lbl)
            col.addWidget(widget)
            return col

        self.name_in = QLineEdit(str(d.get("name") or ""))
        self.name_in.setPlaceholderText("e.g. Basmati Rice 1kg")
        lay.addLayout(_field("Product Name *", self.name_in))

        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(10)

        self.barcode_in = QLineEdit(str(d.get("barcode") or ""))
        self.barcode_in.setPlaceholderText("EAN-13 / GTIN (auto-generated if blank)")
        bc_wrap = QWidget()
        bc_row = QHBoxLayout(bc_wrap)
        bc_row.setContentsMargins(0, 0, 0, 0)
        bc_row.setSpacing(6)
        bc_row.addWidget(self.barcode_in, 1)
        bc_row.addWidget(make_btn("Auto EAN-13", "", self._gen_ean13))
        self.sku_in = QLineEdit(str(d.get("sku") or ""))
        self.sku_in.setPlaceholderText("Defaults to GTIN (editable anytime)")
        self.barcode_in.textChanged.connect(lambda t: None if self.sku_in.isModified() or self.item else self.sku_in.setText(t))
        self.unit_in = QComboBox()
        self.unit_in.setEditable(True)
        self.unit_in.addItems(["pcs", "kg", "g", "L", "ml", "pack", "box", "dozen"])
        if d.get("unit"):
            self.unit_in.setCurrentText(str(d["unit"]))
        grid.addLayout(_field("Primary GTIN", bc_wrap), 0, 0)
        grid.addLayout(_field("SKU ID (defaults to GTIN, editable)", self.sku_in), 0, 1)

        self.cat_cb = QComboBox()
        self.cat_cb.addItem("— Select Category —", None)
        sorted_cats = sorted(
            (categories or []),
            key=lambda c: str(c.get("full_path") or c.get("name") or "").lower(),
        )
        for c in sorted_cats:
            self.cat_cb.addItem(str(c.get("full_path") or c.get("name") or ""), c.get("id"))
        if d.get("category"):
            idx = self.cat_cb.findData(d.get("category"))
            if idx >= 0:
                self.cat_cb.setCurrentIndex(idx)

        self.brand_cb = QComboBox()
        self.brand_cb.addItem("— Select Brand —", None)
        for b in (brands or []):
            self.brand_cb.addItem(str(b.get("name") or ""), b.get("id"))
        if d.get("brand"):
            idx = self.brand_cb.findData(d.get("brand"))
            if idx >= 0:
                self.brand_cb.setCurrentIndex(idx)

        self.vendor_cb = QComboBox()
        self.vendor_cb.addItem("— Default / Self —", None)
        for v in (getattr(parent, "vendors", None) or []):
            self.vendor_cb.addItem(str(v.get("name") or ""), v.get("id"))
        if d.get("vendor"):
            idx = self.vendor_cb.findData(d.get("vendor"))
            if idx >= 0:
                self.vendor_cb.setCurrentIndex(idx)

        row_idx = 1
        if self._use_categories and self._use_brands:
            grid.addLayout(_field("Category", self.cat_cb), row_idx, 0)
            grid.addLayout(_field("Brand", self.brand_cb), row_idx, 1)
            row_idx += 1
        elif self._use_categories:
            grid.addLayout(_field("Category", self.cat_cb), row_idx, 0, 1, 2)
            row_idx += 1
        elif self._use_brands:
            grid.addLayout(_field("Brand", self.brand_cb), row_idx, 0, 1, 2)
            row_idx += 1

        self.mrp_in = QDoubleSpinBox()
        self.mrp_in.setRange(0, 9999999)
        self.mrp_in.setDecimals(2)
        self.mrp_in.setPrefix("₹")
        self.mrp_in.setValue(float(d.get("mrp") or 0))
        self.gst_in = QDoubleSpinBox()
        self.gst_in.setRange(0, 28)
        self.gst_in.setDecimals(2)
        self.gst_in.setSuffix(" %")
        self.gst_in.setValue(float(d.get("gst_rate") or 0))
        grid.addLayout(_field("MRP ₹", self.mrp_in), row_idx, 0)
        grid.addLayout(_field("GST Rate %", self.gst_in), row_idx, 1)
        row_idx += 1

        self.hsn_in = QLineEdit(str(d.get("hsn_code") or ""))
        self.hsn_in.setPlaceholderText("Optional HSN code (e.g. 1006)")
        self.ret_days_in = QSpinBox()
        self.ret_days_in.setRange(0, 365)
        self.ret_days_in.setSuffix(" days")
        self.ret_days_in.setValue(int(d.get("return_window_days") if d.get("return_window_days") is not None else 7))
        grid.addLayout(_field("HSN Code", self.hsn_in), row_idx, 0)
        grid.addLayout(_field("Return Window", self.ret_days_in), row_idx, 1)
        row_idx += 1
        self.kw_in = QLineEdit(str(d.get("search_keywords") or ""))
        self.kw_in.setPlaceholderText("e.g. organic, basmati, long grain, whole wheat (comma-separated)")
        grid.addLayout(_field("Unit", self.unit_in), row_idx, 0)
        grid.addLayout(_field("Supplier / Vendor", self.vendor_cb), row_idx, 1)
        row_idx += 1
        grid.addLayout(_field("Search Keywords (POS & Hinglish)", self.kw_in), row_idx, 0, 1, 2)

        lay.addLayout(grid)

        flags = QHBoxLayout()
        self.loose_cb = QCheckBox("Loose / weight-based item (kg, g, L)")
        self.loose_cb.setChecked(bool(d.get("is_loose_item", False)) if self._loose_enabled else False)
        self.returnable_cb = QCheckBox("Returnable item (allow customer returns)")
        self.returnable_cb.setChecked(bool(d.get("is_returnable", True)))
        self.returnable_cb.toggled.connect(self.ret_days_in.setEnabled)
        self.ret_days_in.setEnabled(self.returnable_cb.isChecked())
        if self._loose_enabled:
            flags.addWidget(self.loose_cb)
            flags.addSpacing(18)
        else:
            self.loose_cb.hide()
        flags.addWidget(self.returnable_cb)
        flags.addStretch()
        lay.addLayout(flags)

        feats = resolve_features()
        profile = str(load_config().get("business_profile") or "GENERAL_GROCERY").upper()
        tips = []
        if feats.get("size_color_variants"):
            tips.append("Size / Color / Style: include tags like 'M, Navy, Slim Fit' in Search Keywords so POS & Hang-Tags find them fast.")
        if feats.get("pharmacy_rx"):
            tips.append("Pharmacy Mode: add Batch & Expiry in 'Inventory & GRN' and mark Schedule H / Rx terms in Search Keywords.")
        if feats.get("serial_warranty"):
            tips.append("Electronics Mode: record Model / Brand here and capture Serial / IMEI & warranty note at POS checkout.")
        tips.append("Set Selling Price & Purchase Cost in 'Store Pricing'. Add Stock, Batch & Expiry in 'Inventory & GRN'.")
        hint = QLabel("  ·  ".join(tips) if len(tips) == 2 else tips[0] + "\n" + tips[-1])
        hint.setStyleSheet("font-size: 11px; color: #64748B;")
        hint.setWordWrap(True)
        lay.addWidget(hint)

        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(make_btn("Cancel", "", self.reject))
        self.save_btn = make_btn("Save Product Master", "PrimaryBtn", self._save)
        row.addWidget(self.save_btn)
        lay.addLayout(row)

    def _gen_ean13(self):
        import random
        body12 = "23" + "".join(str(random.randint(0, 9)) for _ in range(10))
        chk = (10 - (sum(int(ch) * (1 if i % 2 == 0 else 3) for i, ch in enumerate(body12)) % 10)) % 10
        code = body12 + str(chk)
        self.barcode_in.setText(code)
        if not self.sku_in.text().strip():
            self.sku_in.setText(code)

    def _save(self):
        name = self.name_in.text().strip()
        if not name:
            show_error(self, "Validation", "Product name is required.")
            return
        mrp = float(self.mrp_in.value())
        gtin = self.barcode_in.text().strip()
        sku_val = self.sku_in.text().strip() or gtin
        is_loose_val = (
            self.loose_cb.isChecked()
            if self._loose_enabled
            else (bool(self.item.get("is_loose_item", False)) if self.item else False)
        )
        payload = {
            "name": name,
            "barcode": gtin,
            "sku": sku_val,
            "unit": self.unit_in.currentText().strip() or "pcs",
            "mrp": mrp,
            "gst_rate": float(self.gst_in.value()),
            "hsn_code": self.hsn_in.text().strip(),
            "search_keywords": self.kw_in.text().strip(),
            "is_loose_item": is_loose_val,
            "is_returnable": self.returnable_cb.isChecked(),
            "return_window_days": int(self.ret_days_in.value()) if self.returnable_cb.isChecked() else 0,
            "vendor": self.vendor_cb.currentData(),
        }
        if self._use_categories:
            payload["category"] = self.cat_cb.currentData()
        if self._use_brands:
            payload["brand"] = self.brand_cb.currentData()
        sid = load_config().get("active_store_id")
        if sid and not self.item:
            payload["store"] = sid
            payload["selling_price"] = mrp
        self.save_btn.setEnabled(False)
        if self.item:
            item_pk = self.item.get("pos_item_id") or self.item.get("id")
            run_async(
                api.patch,
                on_success=lambda _: (show_info(self, "Updated", f"Product '{name}' updated."), self.accept()),
                on_error=lambda m: (self.save_btn.setEnabled(True), show_error(self, "Save Failed", m)),
                path=f"/pos/items/{item_pk}/",
                json_body=payload,
            )
        else:
            run_async(
                api.post,
                on_success=lambda _: (show_info(self, "Created", f"Product '{name}' added.\nSet Selling Price in 'Store Pricing' & receive stock in 'Inventory & GRN'."), self.accept()),
                on_error=lambda m: (self.save_btn.setEnabled(True), show_error(self, "Create Failed", m)),
                path="/pos/items/",
                json_body=payload,
            )


_EAN_L = ("0001101", "0011001", "0010011", "0111101", "0100011", "0110001", "0101111", "0111011", "0110111", "0001011")
_EAN_G = ("0100111", "0110011", "0011011", "0100001", "0011101", "0111001", "0000101", "0010001", "0001001", "0010111")
_EAN_R = ("1110010", "1100110", "1101100", "1000010", "1011100", "1001110", "1010000", "1000100", "1001000", "1110100")
_EAN_PARITY = ("LLLLLL", "LLGLGG", "LLGGLG", "LLGGGL", "LGLLGG", "LGGLLG", "LGGGLL", "LGLGLG", "LGLGGL", "LGGLGL")


class _Ean13BarcodeWidget(QWidget):
    """True GS1 EAN-13 vector barcode preview (directly scannable on screen)."""
    def __init__(self, height: int = 58, parent=None):
        super().__init__(parent)
        self._code = ""
        self.setFixedHeight(height)
        self.setMinimumWidth(220)

    def set_code(self, code: str):
        self._code = "".join(ch for ch in str(code or "") if ch.isdigit())
        self.update()

    def _encode_bits(self, code: str) -> str:
        if len(code) != 13:
            return ""
        d = [int(c) for c in code]
        parity = _EAN_PARITY[d[0]]
        bits = ["101"]
        for i in range(1, 7):
            bits.append(_EAN_L[d[i]] if parity[i - 1] == "L" else _EAN_G[d[i]])
        bits.append("01010")
        for i in range(7, 13):
            bits.append(_EAN_R[d[i]])
        bits.append("101")
        return "".join(bits)

    def paintEvent(self, event):
        bits = self._encode_bits(self._code)
        if not bits:
            return
        p = QPainter(self)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#0F172A"))
        n = len(bits)  # 95 modules
        mod = max(1, min(3, int((self.width() - 24) / n)))
        total_w = n * mod
        x0 = (self.width() - total_w) // 2
        h = self.height() - 4
        for idx, b in enumerate(bits):
            if b == "1":
                guard = idx < 3 or (45 <= idx <= 49) or idx >= 92
                p.drawRect(x0 + idx * mod, 2, mod, h if guard else max(10, h - 8))


class WeightStickerDialog(FreeDialog):
    """Pre-Packed Loose/Bulk Weight Sticker Generator (GS1 EAN-13 Prefix 20 + PLU + grams/pcs)."""
    def __init__(self, parent, item: dict):
        super().__init__(parent)
        self.item = item
        self.unit = str(item.get("unit") or "kg")
        self.rate = float(item.get("selling_price") or item.get("mrp") or 0)
        self.plu = plu_for_item(item)
        self.prefix = str(load_config().get("weight_barcode_prefix") or "20")
        self.setWindowTitle(f"Print Loose Weight Sticker — {item.get('name')}")
        self.setFixedWidth(500)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)

        hdr = QLabel(f"{item.get('name')}   ·   PLU #{self.plu:05d}   ·   Rate: {fmt_inr(self.rate)} / {self.unit}")
        hdr.setWordWrap(True)
        hdr.setStyleSheet("font-size: 13px; font-weight: 700; color: #4ADE80;")
        lay.addWidget(hdr)

        # 1-tap Preset Buttons (10g, 50g, 100g, 250g, 500g, 1kg  OR  1/2/6/12/30 pcs for eggs!)
        presets = get_presets_for_unit(self.unit)
        p_grid = QGridLayout()
        p_grid.setSpacing(6)
        for idx, (lbl, q_val) in enumerate(presets):
            b = make_btn(f"{lbl}\n{fmt_inr(self.rate * q_val)}", "", lambda checked=False, q=q_val: self._set_qty(q))
            b.setMinimumHeight(46)
            p_grid.addWidget(b, idx // 3, idx % 3)
        lay.addLayout(p_grid)

        form = QFormLayout()
        form.setSpacing(8)
        self.qty_in = QDoubleSpinBox()
        if is_piece_unit(self.unit):
            self.qty_in.setRange(1, 9999); self.qty_in.setDecimals(0); self.qty_in.setValue(12); self.qty_in.setSuffix(f" {self.unit}")
        else:
            self.qty_in.setRange(0.005, 99.999); self.qty_in.setDecimals(3); self.qty_in.setValue(0.500); self.qty_in.setSuffix(f" {self.unit}")
        self.qty_in.valueChanged.connect(self._refresh_preview)
        self.copies_in = QSpinBox(); self.copies_in.setRange(1, 200); self.copies_in.setValue(1)
        form.addRow(f"Pack Net Qty ({self.unit}):", self.qty_in)
        form.addRow("Sticker Copies:", self.copies_in)
        lay.addLayout(form)

        # Crisp White Sticker Card with REAL Scannable EAN-13 Barcode Preview
        self.pv_card = QFrame()
        self.pv_card.setStyleSheet(
            "QFrame { background: #FFFFFF; border: 1.5px dashed #64748B; border-radius: 10px; }"
        )
        pvl = QVBoxLayout(self.pv_card)
        pvl.setContentsMargins(16, 12, 16, 12)
        pvl.setSpacing(3)
        self.pv_name_lbl = QLabel("")
        self.pv_name_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pv_name_lbl.setStyleSheet("font-size: 13px; font-weight: 800; color: #0F172A; border: none; background: transparent;")
        self.pv_meta_lbl = QLabel("")
        self.pv_meta_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pv_meta_lbl.setStyleSheet("font-size: 10.5px; font-weight: 600; color: #475569; border: none; background: transparent;")
        self.pv_bars = _Ean13BarcodeWidget(height=58)
        self.pv_code_lbl = QLabel("")
        self.pv_code_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pv_code_lbl.setStyleSheet(
            "font-family: 'Consolas', 'DejaVu Sans Mono', monospace; font-size: 12.5px; "
            "font-weight: 700; color: #0F172A; letter-spacing: 2px; border: none; background: transparent;"
        )
        self.pv_price_lbl = QLabel("")
        self.pv_price_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pv_price_lbl.setStyleSheet("font-size: 15px; font-weight: 800; color: #15803D; border: none; background: transparent;")
        for w in (self.pv_name_lbl, self.pv_meta_lbl, self.pv_bars, self.pv_code_lbl, self.pv_price_lbl):
            pvl.addWidget(w)
        lay.addWidget(self.pv_card)
        self._refresh_preview()

        btns = QHBoxLayout()
        btns.addStretch()
        btns.addWidget(make_btn("Cancel", "", self.reject))
        btns.addWidget(make_btn("Print Weight Sticker", "PrimaryBtn", self._print, icon_name="printer"))
        lay.addLayout(btns)

    def _set_qty(self, q: float):
        self.qty_in.setValue(float(q))

    def _refresh_preview(self):
        q = float(self.qty_in.value())
        price = round(self.rate * q, 2)
        ean = build_weight_ean13(self.plu, q, unit=self.unit, prefix=self.prefix)
        wt_txt = format_preset_qty(q, self.unit)
        self.pv_name_lbl.setText(str(self.item.get("name") or ""))
        self.pv_meta_lbl.setText(f"Net: {wt_txt}   ·   Rate: {fmt_inr(self.rate)}/{self.unit}")
        self.pv_bars.set_code(ean)
        self.pv_code_lbl.setText(f"{ean[0]}  {ean[1:7]}  {ean[7:13]}" if len(ean) == 13 else ean)
        self.pv_price_lbl.setText(f"PRICE: {fmt_inr(price)}")

    def _print(self):
        q = float(self.qty_in.value())
        price = round(self.rate * q, 2)
        ean = build_weight_ean13(self.plu, q, unit=self.unit, prefix=self.prefix)
        wt_txt = format_preset_qty(q, self.unit)
        label = {
            "name": str(self.item.get("name") or "Loose Item"),
            "barcode": ean,
            "subtitle": f"Net: {wt_txt}  @ {fmt_inr(self.rate)}/{self.unit}",
            "price": f"{price:.2f}",
            "mrp": f"{price:.2f}",
            "copies": int(self.copies_in.value()),
        }
        run_async(
            lambda: print_barcode_labels([label], width_mm=50, height_mm=30, gap_mm=2, columns=1),
            on_success=lambda res: (
                show_info(self, "Weight Sticker Printed", f"{res[1]}\nBarcode: {ean}") if res[0]
                else show_error(self, "Print Failed", res[1])
            ),
            on_error=lambda m: show_error(self, "Print Error", m),
        )


class StorePricingDialog(FreeDialog):
    """Dedicated Pricing & Margin editor decoupled from Product Master."""
    def __init__(self, parent, item: dict):
        super().__init__(parent)
        self.item = item
        self.setWindowTitle(f"Store Pricing — {item.get('name')}")
        self.setFixedWidth(440)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(10)

        meta = QLabel(f"GTIN: {item.get('barcode') or '—'}   ·   SKU: {item.get('sku') or item.get('barcode') or '—'}   ·   Unit: {item.get('unit') or 'pcs'}")
        meta.setStyleSheet("font-size: 11.5px; color: #64748B;")
        lay.addWidget(meta)

        self.mrp_in = QDoubleSpinBox(); self.mrp_in.setRange(0, 9999999); self.mrp_in.setDecimals(2); self.mrp_in.setPrefix("₹")
        self.mrp_in.setValue(float(item.get("mrp") or 0))
        self.cost_in = QDoubleSpinBox(); self.cost_in.setRange(0, 9999999); self.cost_in.setDecimals(2); self.cost_in.setPrefix("₹")
        self.cost_in.setValue(float(item.get("purchase_cost") or 0))
        self.sell_in = QDoubleSpinBox(); self.sell_in.setRange(0, 9999999); self.sell_in.setDecimals(2); self.sell_in.setPrefix("₹")
        self.sell_in.setValue(float(item.get("selling_price") or 0))

        for lbl, w in (("MRP ₹", self.mrp_in), ("Purchase Cost ₹", self.cost_in), ("Selling Price ₹ *", self.sell_in)):
            c = QVBoxLayout(); c.setSpacing(3)
            l = QLabel(lbl); l.setStyleSheet("font-size: 11.5px; font-weight: 700; color: #94A3B8;")
            c.addWidget(l); c.addWidget(w)
            lay.addLayout(c)

        self.margin_lbl = QLabel("")
        self.margin_lbl.setStyleSheet("font-size: 12.5px; font-weight: 700; padding: 6px 10px; border-radius: 7px;")
        lay.addWidget(self.margin_lbl)

        for sp in (self.mrp_in, self.cost_in, self.sell_in):
            sp.valueChanged.connect(self._calc_margin)
        self._calc_margin()

        row = QHBoxLayout(); row.addStretch()
        row.addWidget(make_btn("Cancel", "", self.reject))
        self.save_btn = make_btn("Save Pricing", "SuccessBtn", self._save)
        row.addWidget(self.save_btn)
        lay.addLayout(row)

    def _calc_margin(self):
        mrp = self.mrp_in.value()
        cost = self.cost_in.value()
        sell = self.sell_in.value()
        gst = float(self.item.get("gst_rate") or 0)
        net_ex_gst = sell / (1.0 + gst / 100.0) if gst > 0 else sell
        prof = net_ex_gst - cost
        pct = (prof / net_ex_gst * 100.0) if net_ex_gst > 0 else 0.0
        disc_mrp = max(0.0, mrp - sell)
        if mrp > 0 and sell > mrp + 0.005:
            self.margin_lbl.setText(f"BLOCKED (Legal Metrology): Selling {fmt_inr(sell)} exceeds MRP {fmt_inr(mrp)}!")
            self.margin_lbl.setStyleSheet("font-size: 12px; font-weight: 700; color: #FCA5A5; background: #450A0A; border: 1px solid #DC2626; padding: 6px 10px; border-radius: 7px;")
        elif cost > 0 and net_ex_gst < cost:
            self.margin_lbl.setText(f"WARNING: Below cost by {fmt_inr(abs(prof))} (after {gst:g}% GST)!")
            self.margin_lbl.setStyleSheet("font-size: 12px; font-weight: 700; color: #FCA5A5; background: #450A0A; border: 1px solid #991B1B; padding: 6px 10px; border-radius: 7px;")
        else:
            gst_note = f" (ex-{gst:g}% GST)" if gst > 0 else ""
            self.margin_lbl.setText(f"Net Margin{gst_note}: {fmt_inr(prof)} ({pct:.1f}%)   ·   Customer saves: {fmt_inr(disc_mrp)}")
            self.margin_lbl.setStyleSheet("font-size: 12px; font-weight: 700; color: #4ADE80; background: #0D2E20; border: 1px solid #166534; padding: 6px 10px; border-radius: 7px;")

    def _gen_ean13(self):
        import random
        body12 = "23" + "".join(str(random.randint(0, 9)) for _ in range(10))
        chk = (10 - (sum(int(ch) * (1 if i % 2 == 0 else 3) for i, ch in enumerate(body12)) % 10)) % 10
        code = body12 + str(chk)
        self.barcode_in.setText(code)
        if not self.sku_in.text().strip():
            self.sku_in.setText(code)

    def _save(self):
        sell = round(float(self.sell_in.value()), 2)
        mrp = round(float(self.mrp_in.value()), 2)
        cost = round(float(self.cost_in.value()), 2)
        if sell <= 0:
            show_error(self, "Validation", "Selling price must be greater than 0.")
            return
        if mrp > 0 and sell > mrp + 0.005:
            show_error(self, "Legal Metrology Violation", f"Selling price ({fmt_inr(sell)}) cannot exceed printed MRP ({fmt_inr(mrp)}).")
            return
        if cost > 0 and sell < cost:
            if not confirm(self, "Selling Below Cost", f"Selling price ({fmt_inr(sell)}) is lower than purchase cost ({fmt_inr(cost)}).\nProceed with loss-leader pricing?"):
                return
        payload = {
            "mrp": mrp if mrp > 0 else sell,
            "purchase_cost": cost,
            "selling_price": sell,
        }
        item_pk = self.item.get("pos_item_id") or self.item.get("id")
        self.save_btn.setEnabled(False)
        run_async(
            api.patch,
            on_success=lambda _: (show_info(self, "Pricing Saved", f"Updated pricing for '{self.item.get('name')}'."), self.accept()),
            on_error=lambda m: (self.save_btn.setEnabled(True), show_error(self, "Save Failed", m)),
            path=f"/pos/items/{item_pk}/",
            json_body=payload,
        )


class ProductsModule(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.items: list[dict] = []
        self.categories: list[dict] = []
        self.brands: list[dict] = []
        self.vendors: list[dict] = []
        self._page: int = 1
        self._total_pages: int = 1
        self._total_count: int = 0
        self._loose_enabled: bool = bool(load_config().get("loose_items_enabled", False))

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 14, 20, 14)
        root.setSpacing(10)

        hdr, actions = make_page_header(
            "Products, Categories & Pricing",
            "Clean separation: Master data here · Selling Price in Store Pricing · Stock/Expiry in Inventory & GRN",
        )
        actions.addWidget(make_btn("Add Product", "PrimaryBtn", self._add_item, icon_name="plus"))
        actions.addWidget(make_menu_btn("Item Actions ▾", [
            ("Edit Selected Product", self._edit_selected),
            ("Manage GTINs / Barcodes", self._manage_gtins),
            ("Print Barcode Sticker", self._quick_print_sticker),
            None,
            ("Archive / Restore Selected", self._toggle_archive_selected),
            ("Delete Selected Product", self._delete_selected),
        ]))
        actions.addWidget(make_menu_btn("Bulk && Export ▾", [
            ("Bulk Import CSV…", self._open_bulk_import_dialog),
            ("Bulk Reprice…", self._open_bulk_reprice_dialog),
            None,
            ("Export Catalog CSV…", self._export_csv),
        ]))
        actions.addWidget(make_btn("Refresh", "", lambda: self.on_show(force=True), icon_name="refresh"))
        root.addLayout(hdr)

        self.tabs = QTabWidget()
        self._dirty_master = True
        self._dirty_pricing = True
        self._dirty_loose = True
        self._meta_loaded = False
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(220)
        self._search_timer.timeout.connect(lambda: self._go_page(1))
        self._price_search_timer = QTimer(self)
        self._price_search_timer.setSingleShot(True)
        self._price_search_timer.setInterval(120)
        self._price_search_timer.timeout.connect(self._render_pricing)
        self._loose_search_timer = QTimer(self)
        self._loose_search_timer.setSingleShot(True)
        self._loose_search_timer.setInterval(120)
        self._loose_search_timer.timeout.connect(self._render_loose)
        root.addWidget(self.tabs, 1)

        # Tab 1: Product Master ONLY (no selling price / opening stock clutter!)
        t1 = QWidget()
        l1 = QVBoxLayout(t1)
        l1.setContentsMargins(10, 10, 10, 10)
        l1.setSpacing(8)
        f_bar = QHBoxLayout()
        f_bar.setSpacing(8)
        self.search_in = QLineEdit()
        self.search_in.setPlaceholderText("Search product master by name, GTIN, SKU, category, or brand…")
        self.search_in.textChanged.connect(lambda _: self._search_timer.start())
        self.cat_filter_cb = QComboBox()
        self.cat_filter_cb.addItem("All Categories", None)
        self.cat_filter_cb.currentIndexChanged.connect(lambda _: self._render())
        self.brand_filter_cb = QComboBox()
        self.brand_filter_cb.addItem("All Brands", None)
        self.brand_filter_cb.currentIndexChanged.connect(lambda _: self._render())
        self.hygiene_cb = QComboBox()
        self.hygiene_cb.addItem("All Health", "")
        self.hygiene_cb.addItem("⚠ Loss-Making (Sell < Cost)", "loss")
        self.hygiene_cb.addItem("⚠ Zero / Missing Cost", "zero_cost")
        self.hygiene_cb.addItem("⚠ Missing HSN", "no_hsn")
        self.hygiene_cb.addItem("⚠ Missing Barcode", "no_barcode")
        self.hygiene_cb.currentIndexChanged.connect(lambda _: self._render())
        self.show_archived_cb = QCheckBox("Show Archived")
        self.show_archived_cb.toggled.connect(lambda _: self._go_page(1))
        f_bar.addWidget(self.search_in, 2)
        f_bar.addWidget(self.cat_filter_cb, 1)
        f_bar.addWidget(self.brand_filter_cb, 1)
        f_bar.addWidget(self.hygiene_cb, 1)
        f_bar.addWidget(self.show_archived_cb)
        l1.addLayout(f_bar)
        self.table = make_table(
            ["Product Name", "GTIN", "SKU ID", "Extra GTINs", "Category", "Brand", "Unit", "MRP", "GST %", "HSN", "Returnable", "Loose"],
            stretch_cols=[0],
        )
        self.table.setColumnHidden(11, not self._loose_enabled)
        self.table.doubleClicked.connect(lambda _: self._edit_selected())
        l1.addWidget(self.table, 1)
        pg_bar = QHBoxLayout()
        self.pg_info_lbl = QLabel("Showing 0 products")
        self.pg_info_lbl.setStyleSheet("font-size: 11.5px; color: #94A3B8;")
        self.pg_prev_btn = make_btn("‹ Prev", "", lambda: self._go_page(self._page - 1))
        self.pg_lbl = QLabel("Page 1 of 1")
        self.pg_lbl.setStyleSheet("font-size: 11.5px; font-weight: 700; padding: 0 6px;")
        self.pg_next_btn = make_btn("Next ›", "", lambda: self._go_page(self._page + 1))
        pg_bar.addWidget(self.pg_info_lbl)
        pg_bar.addStretch()
        pg_bar.addWidget(self.pg_prev_btn)
        pg_bar.addWidget(self.pg_lbl)
        pg_bar.addWidget(self.pg_next_btn)
        l1.addLayout(pg_bar)
        self.tabs.addTab(t1, "Products Master")

        # Tab 2: Categories & Brands (dynamically controlled by Settings -> Store Profile toggles)
        t2 = QWidget()
        self._cat_brand_tab = t2
        l2 = QVBoxLayout(t2)
        l2.setContentsMargins(10, 10, 10, 10)
        l2.setSpacing(8)
        cb_row = QHBoxLayout()
        cb_row.setSpacing(12)

        self._cat_panel = QWidget()
        cat_v = QVBoxLayout(self._cat_panel)
        cat_v.setContentsMargins(0, 0, 0, 0)
        cat_v.setSpacing(6)
        cat_bar = QHBoxLayout()
        cat_lbl = QLabel("Categories")
        cat_lbl.setStyleSheet("font-size: 13px; font-weight: 700;")
        cat_bar.addWidget(cat_lbl)
        cat_bar.addStretch()
        cat_bar.addWidget(make_btn("Add Category", "PrimaryBtn", self._add_cat, icon_name="plus"))
        cat_bar.addWidget(make_btn("Edit", "", self._edit_cat))
        cat_bar.addWidget(make_btn("Delete", "DangerBtn", self._delete_cat))
        cat_v.addLayout(cat_bar)
        self.cat_tbl = make_table(["Category", "Parent", "Items"], stretch_cols=[0, 1])
        self.cat_tbl.doubleClicked.connect(lambda _: self._edit_cat())
        cat_v.addWidget(self.cat_tbl, 1)

        self._brand_panel = QWidget()
        br_v = QVBoxLayout(self._brand_panel)
        br_v.setContentsMargins(0, 0, 0, 0)
        br_v.setSpacing(6)
        br_bar = QHBoxLayout()
        br_lbl = QLabel("Brands")
        br_lbl.setStyleSheet("font-size: 13px; font-weight: 700;")
        br_bar.addWidget(br_lbl)
        br_bar.addStretch()
        br_bar.addWidget(make_btn("Add Brand", "PrimaryBtn", self._add_brand, icon_name="plus"))
        br_bar.addWidget(make_btn("Edit", "", self._edit_brand))
        br_bar.addWidget(make_btn("Delete", "DangerBtn", self._delete_brand))
        br_v.addLayout(br_bar)
        self.brand_tbl = make_table(["Brand", "Items"], stretch_cols=[0])
        self.brand_tbl.doubleClicked.connect(lambda _: self._edit_brand())
        br_v.addWidget(self.brand_tbl, 1)

        cb_row.addWidget(self._cat_panel, 1)
        cb_row.addWidget(self._brand_panel, 1)
        l2.addLayout(cb_row, 1)
        self.tabs.addTab(t2, "Categories && Brands")

        # Tab 3: Dedicated Store Pricing & Margin Editor
        t3 = QWidget()
        l3 = QVBoxLayout(t3)
        l3.setContentsMargins(10, 10, 10, 10)
        l3.setSpacing(8)
        pb = QHBoxLayout()
        self.price_search = QLineEdit()
        self.price_search.setPlaceholderText("Search by product name or barcode to update selling price / margin…")
        self.price_search.textChanged.connect(lambda _: self._price_search_timer.start())
        pb.addWidget(self.price_search, 1)
        pb.addWidget(make_btn("Price History", "", self._show_price_history))
        pb.addWidget(make_btn("Edit Pricing", "SuccessBtn", self._edit_pricing))
        l3.addLayout(pb)
        self.price_tbl = make_table(
            ["Product Name", "GTIN", "SKU ID", "Category", "Brand", "MRP", "Cost", "Selling Price", "Margin ₹", "Margin %"],
            stretch_cols=[0],
        )
        self.price_tbl.doubleClicked.connect(lambda _: self._edit_pricing())
        l3.addWidget(self.price_tbl, 1)
        self.tabs.addTab(t3, "Store Pricing")

        # Tab 4: Dedicated Loose & Bulk Items Manager (auto-visible when Loose Mode ON in Settings!)
        t4 = QWidget()
        self._loose_tab = t4
        l4 = QVBoxLayout(t4)
        l4.setContentsMargins(10, 10, 10, 10)
        l4.setSpacing(8)
        lb = QHBoxLayout()
        self.loose_search = QLineEdit()
        self.loose_search.setPlaceholderText("Search loose items by name, PLU code, GTIN, SKU, category, or brand…")
        self.loose_search.textChanged.connect(lambda _: self._loose_search_timer.start())
        lb.addWidget(self.loose_search, 1)
        lb.addWidget(make_btn("Edit Base Rate", "", self._edit_loose_rate))
        lb.addWidget(make_btn("Print Weight Sticker (20…)", "PrimaryBtn", self._print_loose_sticker, icon_name="barcode"))
        l4.addLayout(lb)
        self.loose_mode_badge = QLabel("Editing the 1-unit rate updates all pack sizes (10g → 1kg / pcs) & scale barcodes automatically.")
        self.loose_mode_badge.setStyleSheet("font-size: 11.5px; color: #4ADE80; font-weight: 500;")
        l4.addWidget(self.loose_mode_badge)
        self.loose_tbl = make_table(
            ["Item Name", "PLU Code", "Unit", "1-Unit Rate", "Quick Pack Prices (Auto)", "Stock", "Base GTIN"],
            stretch_cols=[0, 4],
        )
        self.loose_tbl.doubleClicked.connect(lambda _: self._print_loose_sticker())
        l4.addWidget(self.loose_tbl, 1)
        self.tabs.addTab(t4, "Loose && Bulk Items")
        self.tabs.currentChanged.connect(self._on_tab_changed)
        self._apply_feature_flags()
        subscribe_settings_change(self._apply_feature_flags)

    def _on_tab_changed(self, idx: int):
        if idx == 0 and self._dirty_master:
            self._render()
        elif idx == 2 and self._dirty_pricing:
            self._render_pricing()
        elif idx == 3 and self._dirty_loose:
            self._render_loose()

    def _apply_feature_flags(self, store_data: dict | None = None):
        feats = resolve_features(store_data)
        loose_on = bool(feats.get("loose_items", False))
        cats_on = bool(feats.get("use_categories", True))
        brands_on = bool(feats.get("use_brands", True))
        self._loose_enabled = loose_on
        self._use_categories = cats_on
        self._use_brands = brands_on

        # Products Master columns: 4=Category, 5=Brand, 11=Loose
        self.table.setColumnHidden(4, not cats_on)
        self.table.setColumnHidden(5, not brands_on)
        self.table.setColumnHidden(11, not loose_on)
        # Store Pricing columns: 3=Category, 4=Brand
        self.price_tbl.setColumnHidden(3, not cats_on)
        self.price_tbl.setColumnHidden(4, not brands_on)
        for t in (self.table, self.price_tbl):
            ft = getattr(t, "_exidash_fit_timer", None)
            if ft is not None:
                ft.start(40)

        # Categories & Brands tab & sub-panels
        cb_idx = self.tabs.indexOf(self._cat_brand_tab)
        self.tabs.setTabVisible(cb_idx, cats_on or brands_on)
        self._cat_panel.setVisible(cats_on)
        self._brand_panel.setVisible(brands_on)
        if cats_on and brands_on:
            self.tabs.setTabText(cb_idx, "Categories && Brands")
        elif cats_on:
            self.tabs.setTabText(cb_idx, "Categories")
        elif brands_on:
            self.tabs.setTabText(cb_idx, "Brands")

        self.tabs.setTabVisible(self.tabs.indexOf(self._loose_tab), loose_on)
        if not self.tabs.isTabVisible(self.tabs.currentIndex()):
            self.tabs.setCurrentIndex(0)

    def _go_page(self, page: int):
        self._page = max(1, min(max(1, self._total_pages), page))
        self.on_show(force=False)

    def on_show(self, force: bool = False):
        sid = load_config().get("active_store_id")
        self._apply_feature_flags()
        # Instant <15ms render from local SQLite cache while refreshing full list in background!
        if not self.items:
            cached = lookup_offline_catalog("", limit=5000)
            if cached:
                normed = []
                for it in cached:
                    if it.get("pos_item_id") or it.get("id"):
                        row = dict(it)
                        if row.get("pos_item_id") and not str(row.get("id") or "").isdigit():
                            row["id"] = row["pos_item_id"]
                        normed.append(row)
                self.items = normed
                self._dirty_master = self._dirty_pricing = self._dirty_loose = True
                self._on_tab_changed(self.tabs.currentIndex())
        params: dict = {"page": self._page, "page_size": 200}
        if sid:
            params["store"] = sid
        q = self.search_in.text().strip() if hasattr(self, "search_in") else ""
        if q:
            params["search"] = q
        if hasattr(self, "show_archived_cb") and self.show_archived_cb.isChecked():
            params["include_inactive"] = "true"
        run_async(api.get, on_success=self._on_loaded, on_error=lambda m: show_error(self, "Products Error", m), path="/pos/items/", params=params)
        if force or not self._meta_loaded:
            self._meta_loaded = True
            if sid:
                run_async(api.get, on_success=self._on_store_cfg, on_error=lambda _: None, path=f"/admin/stores/{sid}/")
            if self._use_categories:
                run_async(api.get, on_success=self._on_cats, on_error=lambda _: None, path="/admin/categories/")
            if self._use_brands:
                run_async(api.get, on_success=self._on_brands, on_error=lambda _: None, path="/admin/brands/")
            run_async(api.get, on_success=lambda d: setattr(self, "vendors", unwrap_list(d)), on_error=lambda _: None, path="/admin/vendors/active_list/")

    def _on_store_cfg(self, data):
        if isinstance(data, dict):
            persist_store_features_locally(data)
            self._apply_feature_flags(data)
            if self.tabs.currentIndex() == 3:
                self._render_loose()
            else:
                self._dirty_loose = True

    def _on_loaded(self, data):
        if isinstance(data, dict) and "results" in data:
            self.items = list(data.get("results") or [])
            self._total_count = int(data.get("count") or len(self.items))
            self._total_pages = max(1, int(data.get("total_pages") or 1))
            self._page = int(data.get("current_page") or self._page)
        else:
            self.items = unwrap_list(data)
            self._total_count = len(self.items)
            self._total_pages = 1
            self._page = 1
        if hasattr(self, "pg_info_lbl"):
            self.pg_info_lbl.setText(f"Showing {len(self.items)} of {self._total_count:,} products")
            self.pg_lbl.setText(f"Page {self._page} of {self._total_pages}")
            self.pg_prev_btn.setEnabled(self._page > 1)
            self.pg_next_btn.setEnabled(self._page < self._total_pages)
        self._dirty_master = True
        self._dirty_pricing = True
        self._dirty_loose = True
        self._on_tab_changed(self.tabs.currentIndex())

    def _on_cats(self, data):
        self.categories = unwrap_list(data)
        by_id = {c.get("id"): c.get("name") for c in self.categories}
        sorted_cats = sorted(self.categories, key=lambda c: str(c.get("full_path") or c.get("name") or "").lower())
        if hasattr(self, "cat_filter_cb"):
            prev = self.cat_filter_cb.currentData()
            self.cat_filter_cb.blockSignals(True)
            self.cat_filter_cb.clear()
            self.cat_filter_cb.addItem("All Categories", None)
            for c in sorted_cats:
                self.cat_filter_cb.addItem(str(c.get("full_path") or c.get("name") or ""), c.get("name"))
            if prev:
                idx = self.cat_filter_cb.findData(prev)
                if idx >= 0:
                    self.cat_filter_cb.setCurrentIndex(idx)
            self.cat_filter_cb.blockSignals(False)
        self.cat_tbl.setUpdatesEnabled(False)
        try:
            self.cat_tbl.setRowCount(len(sorted_cats))
            for i, c in enumerate(sorted_cats):
                pid = c.get("parent")
                parent_lbl = by_id.get(pid) if pid else "Top-Level"
                cnt = int(c.get("pos_items_count") or c.get("products_count") or 0)
                set_cell(self.cat_tbl, i, 0, c.get("name") or "—", bold=not bool(pid), user_data=c)
                set_cell(self.cat_tbl, i, 1, str(parent_lbl or "Top-Level"), color="#94A3B8" if not pid else "#60A5FA")
                set_cell(self.cat_tbl, i, 2, str(cnt), align_right=True)
        finally:
            self.cat_tbl.setUpdatesEnabled(True)

    def _on_brands(self, data):
        self.brands = unwrap_list(data)
        if hasattr(self, "brand_filter_cb"):
            prev = self.brand_filter_cb.currentData()
            self.brand_filter_cb.blockSignals(True)
            self.brand_filter_cb.clear()
            self.brand_filter_cb.addItem("All Brands", None)
            for b in self.brands:
                self.brand_filter_cb.addItem(str(b.get("name") or ""), b.get("name"))
            if prev:
                idx = self.brand_filter_cb.findData(prev)
                if idx >= 0:
                    self.brand_filter_cb.setCurrentIndex(idx)
            self.brand_filter_cb.blockSignals(False)
        self.brand_tbl.setUpdatesEnabled(False)
        try:
            self.brand_tbl.setRowCount(len(self.brands))
            for i, b in enumerate(self.brands):
                cnt = int(b.get("pos_items_count") or b.get("products_count") or 0)
                set_cell(self.brand_tbl, i, 0, b.get("name") or "—", bold=True, user_data=b)
                set_cell(self.brand_tbl, i, 1, str(cnt), align_right=True)
        finally:
            self.brand_tbl.setUpdatesEnabled(True)

    def _render(self):
        self._dirty_master = False
        q = self.search_in.text().strip().lower()
        cf = self.cat_filter_cb.currentData() if hasattr(self, "cat_filter_cb") else None
        bf = self.brand_filter_cb.currentData() if hasattr(self, "brand_filter_cb") else None
        hf = self.hygiene_cb.currentData() if hasattr(self, "hygiene_cb") else ""
        def _hygiene_ok(it):
            if not hf:
                return True
            cost = float(it.get("purchase_cost") or 0)
            sp = float(it.get("selling_price") or it.get("mrp") or 0)
            if hf == "loss":
                return cost > 0 and sp < cost
            if hf == "zero_cost":
                return cost <= 0
            if hf == "no_hsn":
                return not str(it.get("hsn_code") or "").strip()
            if hf == "no_barcode":
                return not str(it.get("barcode") or "").strip()
            return True
        rows = [
            it for it in self.items
            if (not cf or str(it.get("category_name") or "") == cf)
            and (not bf or str(it.get("brand_name") or "") == bf)
            and _hygiene_ok(it)
            and (
                not q
                or q in str(it.get("name") or "").lower()
                or q in str(it.get("barcode") or "").lower()
                or q in str(it.get("sku") or "").lower()
                or any(q in str(g).lower() for g in (it.get("extra_gtins") or []))
                or q in str(it.get("category_name") or "").lower()
                or q in str(it.get("brand_name") or "").lower()
                or q in str(it.get("search_keywords") or "").lower()
            )
        ]
        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(len(rows))
            for i, it in enumerate(rows):
                ret = bool(it.get("is_returnable", True))
                ret_txt = f"Yes ({it.get('return_window_days', 7)}d)" if ret else "No"
                extras = it.get("extra_gtins") or []
                is_act = bool(it.get("is_active", True))
                nm_disp = str(it.get("name") or "—") + ("" if is_act else "  [ARCHIVED]")
                set_cell(self.table, i, 0, nm_disp, bold=is_act, color=None if is_act else "#94A3B8", user_data=it)
                set_cell(self.table, i, 1, it.get("barcode") or "—")
                set_cell(self.table, i, 2, it.get("sku") or it.get("barcode") or "—")
                set_cell(self.table, i, 3, f"+{len(extras)}" if extras else "—", align_right=True, bold=bool(extras), color="#16A34A" if extras else None)
                set_cell(self.table, i, 4, it.get("category_name") or "—")
                set_cell(self.table, i, 5, it.get("brand_name") or "—")
                set_cell(self.table, i, 6, it.get("unit") or "pcs")
                set_cell(self.table, i, 7, fmt_inr(it.get("mrp") or 0), align_right=True)
                set_cell(self.table, i, 8, f"{float(it.get('gst_rate') or 0):g}%", align_right=True)
                set_cell(self.table, i, 9, it.get("hsn_code") or "—")
                set_cell(self.table, i, 10, ret_txt, color="#4ADE80" if ret else "#F87171", bold=True)
                set_cell(self.table, i, 11, "Yes" if it.get("is_loose_item") else "No")
        finally:
            self.table.setUpdatesEnabled(True)

    def _render_pricing(self):
        self._dirty_pricing = False
        q = self.price_search.text().strip().lower()
        rows = [
            it for it in self.items
            if not q or q in str(it.get("name") or "").lower() or q in str(it.get("barcode") or "").lower() or q in str(it.get("sku") or "").lower() or q in str(it.get("search_keywords") or "").lower()
        ]
        self.price_tbl.setUpdatesEnabled(False)
        try:
            self.price_tbl.setRowCount(len(rows))
            for i, it in enumerate(rows):
                mrp = float(it.get("mrp") or 0)
                cost = float(it.get("purchase_cost") or 0)
                sell = float(it.get("selling_price") or 0)
                margin_rs = sell - cost
                margin_pct = (margin_rs / sell * 100.0) if sell > 0 else 0.0
                mcol = "#F87171" if (cost > 0 and sell < cost) else ("#4ADE80" if margin_pct >= 10 else "#FBBF24")
                set_cell(self.price_tbl, i, 0, it.get("name") or "—", bold=True, user_data=it)
                set_cell(self.price_tbl, i, 1, it.get("barcode") or "—")
                set_cell(self.price_tbl, i, 2, it.get("sku") or it.get("barcode") or "—")
                set_cell(self.price_tbl, i, 3, it.get("category_name") or "—")
                set_cell(self.price_tbl, i, 4, it.get("brand_name") or "—")
                set_cell(self.price_tbl, i, 5, fmt_inr(mrp), align_right=True)
                set_cell(self.price_tbl, i, 6, fmt_inr(cost), align_right=True)
                set_cell(self.price_tbl, i, 7, fmt_inr(sell), align_right=True, bold=True)
                set_cell(self.price_tbl, i, 8, fmt_inr(margin_rs), align_right=True, color=mcol, bold=True)
                set_cell(self.price_tbl, i, 9, f"{margin_pct:.1f}%", align_right=True, color=mcol, bold=True)
        finally:
            self.price_tbl.setUpdatesEnabled(True)

    def _render_loose(self):
        self._dirty_loose = False
        if not hasattr(self, "loose_tbl"):
            return
        q = self.loose_search.text().strip().lower() if hasattr(self, "loose_search") else ""
        loose_rows = []
        for it in self.items:
            if not bool(it.get("is_loose_item")):
                continue
            if not q:
                loose_rows.append(it)
                continue
            plu_str = f"{plu_for_item(it):05d}"
            if (
                q in str(it.get("name") or "").lower()
                or q in str(it.get("barcode") or "").lower()
                or q in str(it.get("sku") or "").lower()
                or q in plu_str
                or q in str(it.get("category_name") or "").lower()
                or q in str(it.get("brand_name") or "").lower()
                or q in str(it.get("search_keywords") or "").lower()
            ):
                loose_rows.append(it)
        mode = str(load_config().get("loose_billing_mode") or "COUNTER_WEIGHT").upper()
        pref = str(load_config().get("weight_barcode_prefix") or "20")
        self.loose_mode_badge.setText(
            f"Mode: {'Pre-Packed Weight Barcode (Prefix ' + pref + ')' if mode == 'PREPACK_BARCODE' else 'Counter Weight Popup'}  ·  "
            "Editing the 1-unit rate updates all pack sizes (10g→1kg / pcs) automatically."
        )
        self.loose_tbl.setUpdatesEnabled(False)
        try:
            self.loose_tbl.setRowCount(len(loose_rows))
            for i, it in enumerate(loose_rows):
                unit = str(it.get("unit") or "kg")
                rate = float(it.get("selling_price") or it.get("mrp") or 0)
                plu = plu_for_item(it)
                presets = get_presets_for_unit(unit)
                pack_str = " · ".join(f"{lbl} {fmt_inr(rate * q, 0)}" for lbl, q in presets)
                set_cell(self.loose_tbl, i, 0, it.get("name") or "—", bold=True, user_data=it)
                set_cell(self.loose_tbl, i, 1, f"{plu:05d}", bold=True, color="#60A5FA")
                set_cell(self.loose_tbl, i, 2, unit)
                set_cell(self.loose_tbl, i, 3, f"{fmt_inr(rate)} / {unit}", align_right=True, bold=True)
                set_cell(self.loose_tbl, i, 4, pack_str)
                set_cell(self.loose_tbl, i, 5, f"{float(it.get('stock_quantity') or 0):g} {unit}", align_right=True)
                set_cell(self.loose_tbl, i, 6, it.get("barcode") or "—")
        finally:
            self.loose_tbl.setUpdatesEnabled(True)

    def _edit_loose_rate(self):
        row = self.loose_tbl.currentRow()
        if row < 0:
            show_info(self, "Select Loose Item", "Select a loose item row first.")
            return
        it = self.loose_tbl.item(row, 0).data(Qt.ItemDataRole.UserRole)
        if it and StorePricingDialog(self, it).exec():
            self.on_show()

    def _print_loose_sticker(self):
        row = self.loose_tbl.currentRow()
        if row < 0:
            show_info(self, "Select Loose Item", "Select a loose item row to print a weight/pack barcode sticker.")
            return
        it = self.loose_tbl.item(row, 0).data(Qt.ItemDataRole.UserRole)
        if it:
            WeightStickerDialog(self, it).exec()

    def _selected(self) -> dict | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        return self.table.item(row, 0).data(Qt.ItemDataRole.UserRole)

    def _add_item(self):
        if ProductFormDialog(
            self,
            categories=self.categories,
            brands=self.brands,
            loose_enabled=self._loose_enabled,
            use_categories=self._use_categories,
            use_brands=self._use_brands,
        ).exec():
            self.on_show()

    def _edit_selected(self):
        it = self._selected()
        if not it:
            show_info(self, "Select Product", "Select a product row first.")
            return
        if ProductFormDialog(
            self,
            it,
            categories=self.categories,
            brands=self.brands,
            loose_enabled=self._loose_enabled,
            use_categories=self._use_categories,
            use_brands=self._use_brands,
        ).exec():
            self.on_show()

    def _manage_gtins(self):
        it = self._selected()
        if not it:
            show_info(self, "Select Product", "Select a product row first to add/manage multiple GTINs.")
            return
        ManageGtinsDialog(self, it).exec()
        self.on_show()

    def _edit_pricing(self):
        row = self.price_tbl.currentRow()
        if row < 0:
            show_info(self, "Select Product", "Select a product row in Store Pricing first.")
            return
        it = self.price_tbl.item(row, 0).data(Qt.ItemDataRole.UserRole)
        if it and StorePricingDialog(self, it).exec():
            self.on_show()

    def _add_cat(self):
        dlg = FreeDialog(self)
        dlg.setWindowTitle("Add Category")
        dlg.setFixedWidth(400)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)
        form = QFormLayout()
        name_in = QLineEdit()
        name_in.setPlaceholderText("e.g. Beverages or Soft Drinks")
        parent_cb = QComboBox()
        parent_cb.addItem("— Top-Level (Main Category) —", None)
        for c in sorted(self.categories, key=lambda x: str(x.get("full_path") or x.get("name") or "").lower()):
            if str(c.get("level") or "L1").upper() in ("L1", "L2"):
                parent_cb.addItem(str(c.get("full_path") or c.get("name") or ""), c.get("id"))
        form.addRow("Category Name *:", name_in)
        form.addRow("Parent Category:", parent_cb)
        lay.addLayout(form)
        btns = QHBoxLayout()
        btns.addStretch()
        btns.addWidget(make_btn("Cancel", "", dlg.reject))
        btns.addWidget(make_btn("Save Category", "PrimaryBtn", dlg.accept))
        lay.addLayout(btns)
        if dlg.exec() and name_in.text().strip():
            body = {"name": name_in.text().strip()}
            if parent_cb.currentData():
                body["parent"] = parent_cb.currentData()
            run_async(api.post, on_success=lambda _: self.on_show(force=True), on_error=lambda m: show_error(self, "Error", m), path="/admin/categories/", json_body=body)

    def _edit_cat(self):
        r = self.cat_tbl.currentRow()
        if r < 0:
            show_info(self, "Select Category", "Select a category row to edit.")
            return
        cat = self.cat_tbl.item(r, 0).data(Qt.ItemDataRole.UserRole)
        if not cat:
            return
        new_name, ok = prompt_text(self, "Edit Category", "Category name:", str(cat.get("name") or ""))
        if ok and new_name.strip():
            run_async(api.patch, on_success=lambda _: self.on_show(force=True), on_error=lambda m: show_error(self, "Error", m), path=f"/admin/categories/{cat['id']}/", json_body={"name": new_name.strip()})

    def _delete_cat(self):
        r = self.cat_tbl.currentRow()
        if r < 0:
            show_info(self, "Select Category", "Select a category row to delete.")
            return
        cat = self.cat_tbl.item(r, 0).data(Qt.ItemDataRole.UserRole)
        if not cat or not confirm(self, "Delete Category", f"Delete category '{cat.get('name')}'?"):
            return
        run_async(api.delete, on_success=lambda _: self.on_show(force=True), on_error=lambda m: show_error(self, "Delete Blocked", m), path=f"/admin/categories/{cat['id']}/")

    def _add_brand(self):
        name, ok = prompt_text(self, "Add Brand", "Brand name:")
        if ok and name.strip():
            run_async(api.post, on_success=lambda _: self.on_show(force=True), on_error=lambda m: show_error(self, "Error", m), path="/admin/brands/", json_body={"name": name.strip()})

    def _edit_brand(self):
        r = self.brand_tbl.currentRow()
        if r < 0:
            show_info(self, "Select Brand", "Select a brand row to edit.")
            return
        br = self.brand_tbl.item(r, 0).data(Qt.ItemDataRole.UserRole)
        if not br:
            return
        new_name, ok = prompt_text(self, "Edit Brand", "Brand name:", str(br.get("name") or ""))
        if ok and new_name.strip():
            run_async(api.patch, on_success=lambda _: self.on_show(force=True), on_error=lambda m: show_error(self, "Error", m), path=f"/admin/brands/{br['id']}/", json_body={"name": new_name.strip()})

    def _delete_brand(self):
        r = self.brand_tbl.currentRow()
        if r < 0:
            show_info(self, "Select Brand", "Select a brand row to delete.")
            return
        br = self.brand_tbl.item(r, 0).data(Qt.ItemDataRole.UserRole)
        if not br or not confirm(self, "Delete Brand", f"Delete brand '{br.get('name')}'?"):
            return
        run_async(api.delete, on_success=lambda _: self.on_show(force=True), on_error=lambda m: show_error(self, "Delete Blocked", m), path=f"/admin/brands/{br['id']}/")

    def _toggle_archive_selected(self):
        it = self._selected()
        if not it:
            show_info(self, "Select Product", "Select a product row first.")
            return
        cur_active = bool(it.get("is_active", True))
        verb = "Archive" if cur_active else "Restore"
        if not confirm(self, f"{verb} Product", f"{verb} '{it.get('name')}'?"):
            return
        item_pk = it.get("pos_item_id") or it.get("id")
        run_async(
            api.patch,
            on_success=lambda _: (show_info(self, f"Product {verb}d", f"'{it.get('name')}' updated."), self.on_show()),
            on_error=lambda m: show_error(self, "Update Failed", m),
            path=f"/pos/items/{item_pk}/",
            json_body={"is_active": not cur_active},
        )

    def _quick_print_sticker(self):
        it = self._selected()
        if not it:
            show_info(self, "Select Product", "Select a product row first to print a barcode sticker.")
            return
        code = str(it.get("barcode") or it.get("sku") or "").strip()
        if not code:
            show_error(self, "Missing GTIN", "This product has no barcode yet.")
            return
        qty, ok = QInputDialog.getInt(self, "Print Barcode Stickers", f"Copies for '{it.get('name')}':", 1, 1, 200, 1)
        if not ok:
            return
        label = {
            "name": str(it.get("name") or "Product"),
            "barcode": code,
            "sku": str(it.get("sku") or ""),
            "mrp": str(it.get("mrp") or ""),
            "price": str(it.get("selling_price") or it.get("mrp") or ""),
            "copies": int(qty),
        }
        run_async(
            lambda: print_barcode_labels([label]),
            on_success=lambda r: show_info(self, "Printed", r[1]) if r[0] else show_error(self, "Print Failed", r[1]),
            on_error=lambda m: show_error(self, "Print Error", m),
        )

    def _delete_selected(self):
        it = self._selected()
        if not it:
            return
        if not confirm(self, "Delete Product", f"Delete '{it.get('name')}'?"):
            return
        item_pk = it.get("pos_item_id") or it.get("id")
        run_async(api.delete, on_success=lambda _: self.on_show(), on_error=lambda m: show_error(self, "Delete Failed", m), path=f"/pos/items/{item_pk}/")

    def _export_csv(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export Products CSV", "finovapos_products.csv", "CSV Files (*.csv)")
        if not path:
            return
        try:
            with open(path, "w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(["Name", "Barcode", "Category", "Brand", "Unit", "MRP", "Selling", "Cost", "Stock", "GST %", "HSN", "Returnable"])
                for it in self.items:
                    w.writerow([it.get("name"), it.get("barcode"), it.get("category_name"), it.get("brand_name"), it.get("unit"), it.get("mrp"), it.get("selling_price"), it.get("purchase_cost"), it.get("stock_quantity"), it.get("gst_rate"), it.get("hsn_code"), "Yes" if it.get("is_returnable", True) else "No"])
            show_info(self, "Exported", f"Products saved to:\n{path}")
        except Exception as exc:
            show_error(self, "Export Error", str(exc))

    def _open_bulk_import_dialog(self):
        """Bulk CSV Product Import Wizard with downloadable template + dry-run validation preview."""
        dlg = FreeDialog(self)
        dlg.setWindowTitle("Bulk CSV Product Import Wizard")
        dlg.resize(740, 480)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)
        top = QHBoxLayout()
        info_lbl = QLabel("Columns: name, barcode, sku, unit, mrp, selling_price, purchase_cost, gst_rate, hsn_code")
        info_lbl.setStyleSheet("font-size: 11.5px; color: #94A3B8;")
        top.addWidget(info_lbl, 1)
        top.addWidget(make_btn("Download Template CSV", "", lambda: _dl_tpl()))
        top.addWidget(make_btn("Choose CSV File…", "PrimaryBtn", lambda: _load_csv()))
        lay.addLayout(top)

        pv_tbl = make_table(["Row", "Name", "Barcode", "MRP", "Sell ₹", "GST %", "Validation"], stretch_cols=[1, 6], row_height=30)
        lay.addWidget(pv_tbl, 1)
        status_lbl = QLabel("Load a CSV file to run dry-run validation before importing.")
        status_lbl.setStyleSheet("font-size: 12px; font-weight: 700; color: #93C5FD;")
        lay.addWidget(status_lbl)

        parsed_valid: list[dict] = []

        def _dl_tpl():
            p, _ = QFileDialog.getSaveFileName(dlg, "Save Template CSV", "finovapos_products_template.csv", "CSV Files (*.csv)")
            if not p:
                return
            with open(p, "w", newline="", encoding="utf-8-sig") as fh:
                w = csv.writer(fh)
                w.writerow(["name", "barcode", "sku", "unit", "mrp", "selling_price", "purchase_cost", "gst_rate", "hsn_code"])
                w.writerow(["Tata Salt 1 kg", "8904043901015", "8904043901015", "kg", "30", "28", "24", "0", "250100"])
            show_info(dlg, "Template Saved", f"Template saved to:\n{p}")

        def _load_csv():
            p, _ = QFileDialog.getOpenFileName(dlg, "Select Products CSV", "", "CSV Files (*.csv)")
            if not p:
                return
            parsed_valid.clear()
            rows_ui = []
            try:
                with open(p, "r", encoding="utf-8-sig") as fh:
                    for idx, r in enumerate(csv.DictReader(fh), 2):
                        nm = str(r.get("name") or "").strip()
                        bc = str(r.get("barcode") or "").strip()
                        sku = str(r.get("sku") or bc).strip()
                        unit = str(r.get("unit") or "pcs").strip() or "pcs"
                        try:
                            mrp = float(r.get("mrp") or 0)
                            sp = float(r.get("selling_price") or mrp)
                            cost = float(r.get("purchase_cost") or 0)
                            gst = float(r.get("gst_rate") or 0)
                        except ValueError:
                            rows_ui.append((idx, nm, bc, "—", "—", "—", "Invalid number", False))
                            continue
                        err = ""
                        if not nm:
                            err = "Missing name"
                        elif mrp <= 0 or sp <= 0:
                            err = "MRP & Selling must be > 0"
                        elif sp > mrp:
                            err = "Selling > MRP (Legal Metrology)"
                        elif gst not in (0, 0.25, 3, 5, 12, 18, 28):
                            err = f"Invalid GST slab ({gst}%)"
                        if err:
                            rows_ui.append((idx, nm, bc, fmt_inr(mrp), fmt_inr(sp), f"{gst:g}%", f"✗ {err}", False))
                        else:
                            parsed_valid.append({
                                "name": nm, "barcode": bc, "sku": sku, "unit": unit,
                                "mrp": mrp, "selling_price": sp, "purchase_cost": cost,
                                "gst_rate": gst, "hsn_code": str(r.get("hsn_code") or "").strip(), "quantity": 0,
                                "store_id": load_config().get("active_store_id"),
                            })
                            rows_ui.append((idx, nm, bc, fmt_inr(mrp), fmt_inr(sp), f"{gst:g}%", "✓ Ready", True))
            except Exception as exc:
                show_error(dlg, "CSV Read Error", str(exc))
                return
            pv_tbl.setRowCount(len(rows_ui))
            for ri, (rno, nm, bc, m_s, s_s, g_s, v_s, ok_v) in enumerate(rows_ui):
                set_cell(pv_tbl, ri, 0, str(rno))
                set_cell(pv_tbl, ri, 1, nm, bold=True)
                set_cell(pv_tbl, ri, 2, bc or "(auto)")
                set_cell(pv_tbl, ri, 3, m_s, align_right=True)
                set_cell(pv_tbl, ri, 4, s_s, align_right=True)
                set_cell(pv_tbl, ri, 5, g_s, align_right=True)
                set_cell(pv_tbl, ri, 6, v_s, bold=True, color="#4ADE80" if ok_v else "#F87171")
            status_lbl.setText(f"Dry-run complete: {len(parsed_valid)} valid row(s), {len(rows_ui) - len(parsed_valid)} skipped.")
            imp_btn.setEnabled(len(parsed_valid) > 0)

        def _commit():
            if not parsed_valid:
                return
            imp_btn.setEnabled(False)
            batch = list(parsed_valid)

            def _do():
                ok_c, errs = 0, []
                for item in batch:
                    try:
                        api.post("/pos/items/quick_create/", json_body=item)
                        ok_c += 1
                    except Exception as exc:
                        errs.append(f"{item['name']}: {exc}")
                return ok_c, errs

            run_async(
                _do,
                on_success=lambda res: (
                    show_info(dlg, "Bulk Import Complete", f"Imported {res[0]} product(s)." + (f"\nErrors ({len(res[1])}):\n" + "\n".join(res[1][:5]) if res[1] else "")),
                    dlg.accept(),
                    self.on_show(force=True),
                ),
                on_error=lambda m: (imp_btn.setEnabled(True), show_error(dlg, "Import Failed", m)),
            )

        br = QHBoxLayout(); br.addStretch()
        br.addWidget(make_btn("Close", "", dlg.reject))
        imp_btn = make_btn("Import Valid Products", "SuccessBtn", _commit)
        imp_btn.setEnabled(False)
        br.addWidget(imp_btn)
        lay.addLayout(br)
        dlg.exec()

    def _open_bulk_reprice_dialog(self):
        """Bulk Reprice all currently visible/filtered products with Legal Metrology MRP guard."""
        if not self.items:
            show_info(self, "Bulk Reprice", "No products loaded to reprice.")
            return
        dlg = FreeDialog(self)
        dlg.setWindowTitle(f"Bulk Reprice ({len(self.items)} Loaded Products)")
        dlg.setFixedWidth(460)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)
        form = QFormLayout()
        mode_cb = QComboBox()
        mode_cb.addItem("Discount off MRP (MRP − X%)", "mrp_minus_pct")
        mode_cb.addItem("Increase Selling Price by +X% (capped at MRP)", "sp_plus_pct")
        mode_cb.addItem("Decrease Selling Price by −X%", "sp_minus_pct")
        mode_cb.addItem("Reset Selling Price = MRP", "set_mrp")
        pct_in = QDoubleSpinBox(); pct_in.setRange(0.0, 90.0); pct_in.setDecimals(1); pct_in.setSuffix(" %"); pct_in.setValue(5.0)
        form.addRow("Rule:", mode_cb)
        form.addRow("Percentage:", pct_in)
        lay.addLayout(form)
        br = QHBoxLayout(); br.addStretch()
        br.addWidget(make_btn("Cancel", "", dlg.reject))
        run_b = make_btn("Apply Bulk Reprice", "PrimaryBtn", lambda: _apply())
        br.addWidget(run_b)
        lay.addLayout(br)

        def _apply():
            if not confirm(dlg, "Confirm Bulk Reprice", f"Update selling prices for up to {len(self.items)} loaded product(s)?"):
                return
            run_b.setEnabled(False)
            rule = str(mode_cb.currentData())
            pct = float(pct_in.value())
            targets = list(self.items)

            def _do():
                ok_c = 0
                for it in targets:
                    mrp = float(it.get("mrp") or 0)
                    sp = float(it.get("selling_price") or mrp)
                    if mrp <= 0 and sp <= 0:
                        continue
                    if rule == "mrp_minus_pct" and mrp > 0:
                        new_sp = round(mrp * (1.0 - pct / 100.0), 2)
                    elif rule == "sp_plus_pct":
                        new_sp = round(sp * (1.0 + pct / 100.0), 2)
                    elif rule == "sp_minus_pct":
                        new_sp = round(sp * (1.0 - pct / 100.0), 2)
                    else:
                        new_sp = mrp
                    if mrp > 0:
                        new_sp = min(new_sp, mrp)
                    if new_sp <= 0:
                        continue
                    pk = it.get("pos_item_id") or it.get("id")
                    try:
                        api.patch(f"/pos/items/{pk}/", json_body={"selling_price": new_sp})
                        ok_c += 1
                    except Exception:
                        pass
                return ok_c

            run_async(
                _do,
                on_success=lambda n: (show_info(dlg, "Bulk Reprice Done", f"Updated selling prices on {n} product(s)."), dlg.accept(), self.on_show(force=True)),
                on_error=lambda m: (run_b.setEnabled(True), show_error(dlg, "Bulk Reprice Error", m)),
            )

        dlg.exec()

    def _show_price_history(self):
        r = self.price_tbl.currentRow()
        if r < 0:
            show_info(self, "Price History", "Select a product row in Store Pricing first.")
            return
        it = self.price_tbl.item(r, 0).data(Qt.ItemDataRole.UserRole)
        if not isinstance(it, dict):
            return
        name = str(it.get("name") or "")

        def _show(data):
            logs = [
                l for l in unwrap_list(data)
                if "PRICE" in str(l.get("action") or "").upper()
                or name.lower() in str(l.get("summary") or "").lower()
            ]
            if not logs:
                show_info(self, f"Price History — {name}", "No recorded price change audit entries for this product yet.")
                return
            lines = [
                f"{str(l.get('created_at') or '')[:16].replace('T', ' ')} · {l.get('actor_name') or 'Staff'} · {l.get('summary') or l.get('action')}"
                for l in logs[:25]
            ]
            show_info(self, f"Price History — {name}", "\n".join(lines))

        run_async(
            api.get,
            on_success=_show,
            on_error=lambda m: show_error(self, "Price History Error", m),
            path="/admin/audit-logs/",
            params={"search": name[:30], "page_size": 50},
        )
