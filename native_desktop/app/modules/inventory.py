"""Pure native Qt 6 Inventory & Inbound GRN module.
Tabs: Stock Levels · Inbound Receiving (GRN) · Put-Away Queue · Recent Movements.
"""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..api_client import api
from ..config import fmt_inr, load_config
from ..feature_flags import persist_store_features_locally, resolve_features, subscribe_settings_change, unsubscribe_settings_change
from ..widgets.common import (
    FreeDialog,
    make_btn,
    make_kpi_card,
    make_page_header,
    make_table,
    make_table_search,
    set_cell,
    show_error,
    show_info,
    unwrap_list,
)
from ..workers import run_async


class AdjustStockDialog(FreeDialog):
    def __init__(self, parent, item: dict, is_pos_item: bool = False):
        super().__init__(parent)
        self.item = item
        self.is_pos_item = is_pos_item
        self.setWindowTitle(f"Adjust Stock — {item.get('product_name') or item.get('name') or 'Item'}")
        self.setFixedWidth(420)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 20, 20, 20)
        lay.setSpacing(12)
        cur_qty = float(
            item.get("stock_quantity") if is_pos_item else (
                item.get("on_hand") if item.get("on_hand") is not None else (item.get("quantity") or 0)
            )
        )
        lay.addWidget(QLabel(f"Current On-Hand Stock: {cur_qty:g}"))

        form = QFormLayout()
        self.adj_type = QComboBox(); self.adj_type.addItems(["IN", "OUT", "SET"])
        form.addRow("Action:", self.adj_type)
        self.qty_spin = QDoubleSpinBox(); self.qty_spin.setRange(0, 999999); self.qty_spin.setDecimals(3); self.qty_spin.setValue(1)
        form.addRow("Quantity:", self.qty_spin)
        self.note_in = QLineEdit(); self.note_in.setPlaceholderText("Reason / invoice ref")
        form.addRow("Note:", self.note_in)
        lay.addLayout(form)

        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(make_btn("Cancel", "", self.reject))
        row.addWidget(make_btn("Apply Adjustment", "PrimaryBtn", self._save))
        lay.addLayout(row)

    def _save(self):
        cur = float(
            self.item.get("stock_quantity") if self.is_pos_item else (
                self.item.get("on_hand") if self.item.get("on_hand") is not None else (self.item.get("quantity") or 0)
            )
        )
        val = float(self.qty_spin.value())
        act = self.adj_type.currentText()
        new_qty = cur + val if act == "IN" else (max(0.0, cur - val) if act == "OUT" else val)
        item_id = self.item.get("id")

        def run():
            if self.is_pos_item:
                return api.patch(f"/pos/items/{item_id}/", json_body={"stock_quantity": new_qty})
            return api.patch(f"/admin/inventory/{item_id}/", json_body={"on_hand": new_qty})

        run_async(
            run,
            on_success=lambda _: (show_info(self, "Stock Updated", f"Stock updated from {cur:g} to {new_qty:g}."), self.accept()),
            on_error=lambda m: show_error(self, "Update Failed", m),
        )


class InventoryModule(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.stock_rows: list[tuple[dict, bool]] = []
        self.vendors: list[dict] = []
        self.catalog_items: list[dict] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 16)
        root.setSpacing(14)

        hdr, actions = make_page_header(
            "Inventory & Inbound",
            "Live stock levels, GRN dock receiving, put-away queue & stock movement ledger",
        )
        actions.addWidget(make_btn("Adjust Selected", "PrimaryBtn", self._adjust_selected))
        actions.addWidget(make_btn("Refresh", "", self.on_show, icon_name="refresh"))
        root.addLayout(hdr)

        # KPI Row
        kr = QHBoxLayout()
        kr.setSpacing(12)
        c1, self.k_skus, _ = make_kpi_card("Total Items", "0", icon_name="box", icon_bg="#EFF6FF", icon_fg="#2563EB")
        c2, self.k_low, _ = make_kpi_card("Low Stock", "0", value_color="#D97706", icon_name="alert", icon_bg="#FFFBEB", icon_fg="#D97706")
        c3, self.k_out, _ = make_kpi_card("Out of Stock", "0", value_color="#DC2626", icon_name="alert", icon_bg="#FEF2F2", icon_fg="#DC2626")
        c4, self.k_val, _ = make_kpi_card("Stock Value (Cost)", "₹0", icon_name="cash", icon_bg="#ECFDF5", icon_fg="#059669")
        for c in (c1, c2, c3, c4):
            kr.addWidget(c, 1)
        root.addLayout(kr)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        # Tab 1: Stock Levels
        t1 = QWidget()
        l1 = QVBoxLayout(t1)
        l1.setContentsMargins(14, 14, 14, 14)
        l1.setSpacing(10)
        flt = QHBoxLayout()
        self._stock_search_timer = QTimer(self)
        self._stock_search_timer.setSingleShot(True)
        self._stock_search_timer.setInterval(120)
        self._stock_search_timer.timeout.connect(self._render_stock)
        self.search_in = QLineEdit()
        self.search_in.setPlaceholderText("Filter by product name, GTIN, or SKU…")
        self.search_in.textChanged.connect(lambda _: self._stock_search_timer.start())
        flt.addWidget(self.search_in, 1)
        self.low_cb = QCheckBox("Low / Out of stock only")
        self.low_cb.stateChanged.connect(self._render_stock)
        flt.addWidget(self.low_cb)
        l1.addLayout(flt)
        self.stock_tbl = make_table(
            ["Product", "GTIN / SKU", "Source", "On Hand", "Cost", "Selling", "Status"],
            stretch_cols=[0],
        )
        self.stock_tbl.doubleClicked.connect(lambda _: self._adjust_selected())
        l1.addWidget(self.stock_tbl, 1)
        self.tabs.addTab(t1, "Stock Levels")

        # Tab 2: Inbound GRN Receiving
        t2 = QWidget()
        l2 = QVBoxLayout(t2)
        l2.setContentsMargins(18, 18, 18, 18)
        l2.setSpacing(12)

        grn_card = QFrame()
        grn_card.setObjectName("SurfaceCard")
        g_lay = QVBoxLayout(grn_card)
        g_lay.setContentsMargins(20, 18, 20, 18)
        g_lay.setSpacing(12)
        g_title = QLabel("Receive Stock / Goods Receipt Note (GRN)")
        g_title.setStyleSheet("font-size: 15px; font-weight: 700;")
        g_lay.addWidget(g_title)
        g_sub = QLabel("Record inward delivery from a supplier or direct wholesale purchase. Stock updates immediately on commit.")
        g_sub.setObjectName("MutedLabel")
        g_sub.setWordWrap(True)
        g_lay.addWidget(g_sub)

        form = QFormLayout()
        form.setSpacing(10)
        self.grn_vendor = QComboBox()
        form.addRow("Supplier (default: Self):", self.grn_vendor)
        self.grn_inv = QLineEdit()
        self.grn_inv.setPlaceholderText("Distributor invoice / bill no. (optional)")
        form.addRow("Supplier Bill No.:", self.grn_inv)
        self.grn_item = QComboBox()
        form.addRow("Item to Receive *:", self.grn_item)

        qty_row = QHBoxLayout()
        self.grn_qty = QDoubleSpinBox(); self.grn_qty.setRange(0.01, 999999); self.grn_qty.setDecimals(3); self.grn_qty.setValue(10); self.grn_qty.setPrefix("Total ")
        self.grn_dmg = QDoubleSpinBox(); self.grn_dmg.setRange(0, 999999); self.grn_dmg.setDecimals(3); self.grn_dmg.setValue(0); self.grn_dmg.setPrefix("Damaged ")
        qty_row.addWidget(self.grn_qty, 1)
        qty_row.addWidget(self.grn_dmg, 1)
        form.addRow("Received / Damaged Qty *:", qty_row)

        pr_row = QHBoxLayout()
        self.grn_cost = QDoubleSpinBox(); self.grn_cost.setRange(0, 9999999); self.grn_cost.setDecimals(2); self.grn_cost.setPrefix("Cost/Unit ₹")
        self.grn_total_bill = QDoubleSpinBox(); self.grn_total_bill.setRange(0, 99999999); self.grn_total_bill.setDecimals(2); self.grn_total_bill.setPrefix("Total Bill ₹")
        self.grn_mrp = QDoubleSpinBox(); self.grn_mrp.setRange(0, 9999999); self.grn_mrp.setDecimals(2); self.grn_mrp.setPrefix("MRP ₹")
        self.grn_sell = QDoubleSpinBox(); self.grn_sell.setRange(0, 9999999); self.grn_sell.setDecimals(2); self.grn_sell.setPrefix("Sell ₹")
        self._syncing_grn_cost = False
        self.grn_total_bill.valueChanged.connect(self._on_grn_total_changed)
        self.grn_cost.valueChanged.connect(self._on_grn_unit_cost_changed)
        self.grn_qty.valueChanged.connect(self._on_grn_unit_cost_changed)
        pr_row.addWidget(self.grn_cost, 1)
        pr_row.addWidget(self.grn_total_bill, 1)
        pr_row.addWidget(self.grn_mrp, 1)
        pr_row.addWidget(self.grn_sell, 1)
        form.addRow("Unit Cost / Total Bill / MRP / Sell:", pr_row)
        self.grn_calc_hint = QLabel("Bulk entry: enter Quantity and Total Bill Amount to auto-calculate unit cost.")
        self.grn_calc_hint.setStyleSheet("font-size: 11px; color: #94A3B8;")
        self.grn_calc_hint.setWordWrap(True)
        form.addRow("", self.grn_calc_hint)

        be_row = QHBoxLayout()
        self.grn_batch = QLineEdit()
        self.grn_batch.setPlaceholderText("Batch No. (auto if blank)")
        self.grn_expiry = QLineEdit()
        self.grn_expiry.setPlaceholderText("Expiry YYYY-MM-DD (optional)")
        be_row.addWidget(self.grn_batch, 1)
        be_row.addWidget(self.grn_expiry, 1)
        form.addRow("Batch & Expiry:", be_row)
        g_lay.addLayout(form)

        self.grn_item.currentIndexChanged.connect(self._on_grn_item_pick)

        grn_btns = QHBoxLayout()
        grn_btns.addStretch()
        grn_btns.addWidget(make_btn("Commit Stock Inward (GRN)", "PrimaryBtn", self._submit_grn, icon_name="check"))
        g_lay.addLayout(grn_btns)
        l2.addWidget(grn_card)
        l2.addStretch()
        self.tabs.addTab(t2, "Inbound / GRN Receive")

        # Tab 3: Put-Away Queue (shown automatically only when Bin Tracking is ON in Settings)
        t3 = QWidget()
        self._putaway_tab = t3
        l3 = QVBoxLayout(t3)
        l3.setContentsMargins(14, 14, 14, 14)
        pa_bar = QHBoxLayout()
        self.bin_mode_lbl = QLabel("Bin Tracking ON — Assign received GRN stock to rack/bin locations.")
        self.bin_mode_lbl.setStyleSheet("font-size: 11.5px; color: #4ADE80; font-weight: 600;")
        pa_bar.addWidget(self.bin_mode_lbl, 1)
        pa_bar.addWidget(make_btn("Auto-Generate Bins", "SuccessBtn", self._open_bulk_bin_gen, icon_name="plus"))
        l3.addLayout(pa_bar)
        self.putaway_tbl = make_table(
            ["GRN Item", "Product", "Batch", "Qty", "Status"],
            stretch_cols=[1],
        )
        pa_bar.addWidget(make_table_search(self.putaway_tbl, "Search put-away…"))
        l3.addWidget(self.putaway_tbl, 1)
        self.tabs.addTab(t3, "Put-Away Queue")

        # Tab 4: Recent Movements
        t4 = QWidget()
        l4 = QVBoxLayout(t4)
        l4.setContentsMargins(14, 14, 14, 14)
        l4.setSpacing(8)
        self.mov_tbl = make_table(
            ["Date", "Product", "Type", "Qty Change", "Reference", "Note"],
            stretch_cols=[1, 5],
        )
        m_bar = QHBoxLayout()
        m_bar.addWidget(make_table_search(self.mov_tbl, "Search movements by product, type, or ref…"), 1)
        m_bar.addStretch()
        l4.addLayout(m_bar)
        l4.addWidget(self.mov_tbl, 1)
        self.tabs.addTab(t4, "Movements")

        # Tab 5: Expiry Alerts & Batches
        t5 = QWidget()
        self._expiry_tab = t5
        l5 = QVBoxLayout(t5)
        l5.setContentsMargins(14, 14, 14, 14)
        l5.setSpacing(10)
        self.exp_tbl = make_table(
            ["Product", "Batch / Barcode", "Source", "Qty", "Expiry Date", "Days Left", "Status"],
            stretch_cols=[0],
        )
        ef = QHBoxLayout()
        ef.addWidget(make_table_search(self.exp_tbl, "Search product, batch, or barcode…"), 1)
        ef.addWidget(QLabel("Filter:"))
        self.exp_filter = QComboBox()
        self.exp_filter.addItems(["All with Expiry", "Expiring ≤ 30 Days", "Expired Only"])
        self.exp_filter.currentTextChanged.connect(lambda _: self._render_expiry())
        ef.addWidget(self.exp_filter)
        ef.addStretch()
        l5.addLayout(ef)
        l5.addWidget(self.exp_tbl, 1)
        self.tabs.addTab(t5, "Expiry && Batches")
        self._batches_raw: list[dict] = []

        # Tab 6: Physical Stock Audit (Cycle Counts)
        t6 = QWidget()
        l6 = QVBoxLayout(t6)
        l6.setContentsMargins(14, 14, 14, 14)
        l6.setSpacing(8)
        self.cc_tbl = make_table(["Audit ID", "Date", "Created By", "Status", "Notes"], stretch_cols=[4])
        cc_bar = QHBoxLayout()
        cc_bar.addWidget(make_table_search(self.cc_tbl, "Search audits…"), 1)
        cc_bar.addStretch()
        cc_bar.addWidget(make_btn("+ Start Stock Audit (Cycle Count)", "PrimaryBtn", self._start_cycle_count))
        l6.addLayout(cc_bar)
        l6.addWidget(self.cc_tbl, 1)
        self.tabs.addTab(t6, "Cycle Count / Audit")
        self._apply_feature_flags()
        subscribe_settings_change(self._apply_feature_flags)

    def _apply_feature_flags(self, store_data: dict | None = None):
        feats = resolve_features(store_data)
        bin_on = bool(feats.get("bin_tracking", False))
        exp_on = bool(feats.get("batch_expiry", True))
        p_idx = self.tabs.indexOf(self._putaway_tab)
        if p_idx >= 0:
            self.tabs.setTabVisible(p_idx, bin_on)
        e_idx = self.tabs.indexOf(self._expiry_tab)
        if e_idx >= 0:
            self.tabs.setTabVisible(e_idx, exp_on)
        if not self.tabs.isTabVisible(self.tabs.currentIndex()):
            self.tabs.setCurrentIndex(0)
        self.bin_mode_lbl.setText(
            "Bin Tracking ON — Put-Away & Cycle Count track exact rack/bin locations."
            if bin_on else
            "Bin Tracking OFF — Direct floor stock mode enabled (change in Settings → Store Profile)."
        )

    def on_show(self):
        self._apply_feature_flags()
        sid = load_config().get("active_store_id")
        if sid:
            run_async(api.get, on_success=self._apply_bin_mode, on_error=lambda _: None, path=f"/admin/stores/{sid}/")
        # Fetch BOTH warehouse inventory records and standalone PosItems so single-store shows everything
        run_async(self._load_all_stock, on_success=self._on_stock_loaded, on_error=lambda m: show_error(self, "Inventory Error", m), store_id=sid)
        run_async(api.get, on_success=self._on_vendors, on_error=lambda _: None, path="/admin/vendors/", params={"page_size": 100})
        if resolve_features().get("bin_tracking", False):
            run_async(api.get, on_success=self._on_putaway, on_error=lambda _: None, path="/inventory/procurement/putaway-queue/")
        m_params = {"page_size": 100}
        if sid:
            m_params["store"] = sid
        run_async(api.get, on_success=self._on_movs, on_error=lambda _: None, path="/inventory/movements/", params=m_params)
        run_async(api.get, on_success=self._on_batches, on_error=lambda _: None, path="/inventory/batches/", params={"page_size": 200})
        run_async(api.get, on_success=self._on_cycle_counts, on_error=lambda _: None, path="/inventory/cycle-counts/", params={"store_id": sid} if sid else None)

    def _apply_bin_mode(self, store_data):
        if not isinstance(store_data, dict):
            return
        persist_store_features_locally(store_data)
        self._apply_feature_flags(store_data)

    def _on_cycle_counts(self, data):
        rows = unwrap_list(data)
        self.cc_tbl.setRowCount(len(rows))
        for i, c in enumerate(rows):
            set_cell(self.cc_tbl, i, 0, f"CC-{c.get('id')}", bold=True)
            set_cell(self.cc_tbl, i, 1, str(c.get("created_at") or "")[:16].replace("T", " "))
            set_cell(self.cc_tbl, i, 2, c.get("created_by_name") or "Staff")
            set_cell(self.cc_tbl, i, 3, str(c.get("status") or "OPEN"), bold=True, color="#15803D" if c.get("status") == "COMPLETED" else "#D97706")
            set_cell(self.cc_tbl, i, 4, c.get("notes") or "")

    def _open_bulk_bin_gen(self):
        from .barcodes import BulkBinGeneratorDialog
        if BulkBinGeneratorDialog(self).exec():
            self.on_show()

    def _start_cycle_count(self):
        sid = load_config().get("active_store_id")
        run_async(
            api.post,
            on_success=lambda _: (show_info(self, "Audit Started", "Physical stock cycle count session created."), self.on_show()),
            on_error=lambda m: show_error(self, "Cycle Count Error", m),
            path="/inventory/cycle-counts/",
            json_body={"store": sid, "notes": "Routine shelf audit"},
        )

    def _load_all_stock(self, store_id):
        params = {"page_size": 1000}
        if store_id:
            params["store"] = store_id
        pos_list = unwrap_list(api.get("/pos/items/", params=params))
        # Single-store POS uses PosItem as the unified stock source; only include
        # any legacy unlinked Warehouse rows with positive on_hand not already in PosItem.
        inv_list = []
        try:
            raw_inv = unwrap_list(api.get("/admin/inventory/", params={"page_size": 500, **({"store": store_id} if store_id else {})}))
            pos_prod_ids = {p.get("linked_online_product") for p in pos_list if p.get("linked_online_product")}
            pos_barcodes = {str(p.get("barcode") or "").strip() for p in pos_list if str(p.get("barcode") or "").strip()}
            seen_inv_prods = set()
            for r in raw_inv:
                pid = r.get("product")
                bc = str(r.get("product_barcode") or r.get("barcode") or r.get("product_sku") or r.get("sku") or "").strip()
                qty = float(r.get("on_hand") if r.get("on_hand") is not None else (r.get("quantity") or 0))
                if pid in pos_prod_ids or (bc and bc in pos_barcodes) or pid in seen_inv_prods or qty <= 0:
                    continue
                seen_inv_prods.add(pid)
                inv_list.append(r)
        except Exception:
            inv_list = []
        return inv_list, pos_list

    def _on_stock_loaded(self, pair):
        inv_list, pos_list = pair
        self.stock_rows = [(p, True) for p in pos_list] + [(r, False) for r in inv_list]
        self.catalog_items = pos_list + inv_list

        # Populate GRN dropdown
        self.grn_item.blockSignals(True)
        self.grn_item.clear()
        for it in pos_list:
            self.grn_item.addItem(f"{it.get('name')}  [{it.get('barcode') or 'no-bc'}]", ("POS", it))
        for it in inv_list:
            self.grn_item.addItem(f"{it.get('product_name') or it.get('name')}  [{it.get('product_barcode') or it.get('barcode') or it.get('product_sku') or it.get('sku') or ''}]  (Stock)", ("INV", it))
        self.grn_item.blockSignals(False)
        self._on_grn_item_pick(self.grn_item.currentIndex())

        low = out = 0
        val = 0.0
        for r, is_pos in self.stock_rows:
            qty = float(r.get("stock_quantity") if is_pos else (r.get("on_hand") if r.get("on_hand") is not None else (r.get("quantity") or 0)))
            cost = float(r.get("purchase_cost") or r.get("purchase_price") or r.get("cost_price") or r.get("selling_price") or 0)
            if qty <= 0:
                out += 1
            elif qty <= 5:
                low += 1
            if qty > 0:
                val += qty * cost
        self.k_skus.setText(str(len(self.stock_rows)))
        self.k_low.setText(str(low))
        self.k_out.setText(str(out))
        self.k_val.setText(fmt_inr(val, 0))
        self._render_stock()

    def _on_grn_total_changed(self):
        if getattr(self, "_syncing_grn_cost", False):
            return
        qty = float(self.grn_qty.value())
        tot = float(self.grn_total_bill.value())
        if qty > 0 and tot > 0:
            self._syncing_grn_cost = True
            self.grn_cost.setValue(round(tot / qty, 2))
            self._syncing_grn_cost = False
            self.grn_calc_hint.setText(f"Auto unit cost: {fmt_inr(tot / qty)} / unit   ({qty:g} units = {fmt_inr(tot)} total)")

    def _on_grn_unit_cost_changed(self):
        if getattr(self, "_syncing_grn_cost", False):
            return
        qty = float(self.grn_qty.value())
        uc = float(self.grn_cost.value())
        if qty > 0 and uc > 0:
            self._syncing_grn_cost = True
            self.grn_total_bill.setValue(round(qty * uc, 2))
            self._syncing_grn_cost = False
            self.grn_calc_hint.setText(f"Bulk total: {qty:g} × {fmt_inr(uc)} = {fmt_inr(qty * uc)}")

    def _on_grn_item_pick(self, idx: int):
        data = self.grn_item.itemData(idx)
        if not data:
            return
        _kind, it = data
        self.grn_cost.setValue(float(it.get("purchase_cost") or it.get("cost_price") or 0))
        self.grn_mrp.setValue(float(it.get("mrp") or it.get("selling_price") or 0))
        self.grn_sell.setValue(float(it.get("selling_price") or it.get("price") or 0))

    def _on_vendors(self, data):
        self.vendors = unwrap_list(data)
        self.grn_vendor.clear()
        # Sort so "Self" always appears first & selected by default!
        self.vendors.sort(key=lambda v: (0 if "self" in str(v.get("name") or "").lower() else 1, str(v.get("name") or "")))
        for v in self.vendors:
            vname = str(v.get("name") or f"Vendor #{v.get('id')}").strip()
            if "self" in vname.lower() and ("direct wholesale" in vname.lower() or "self purchase" in vname.lower()):
                vname = "Self"
            self.grn_vendor.addItem(vname, v.get("id"))
        if not self.vendors:
            self.grn_vendor.addItem("Self", None)

    def _submit_grn(self):
        data = self.grn_item.currentData()
        if not data:
            show_error(self, "Select Item", "Select an item to receive first.")
            return
        kind, it = data
        qty = float(self.grn_qty.value())
        dmg = float(self.grn_dmg.value())
        if dmg > qty:
            show_error(self, "Validation", "Damaged quantity cannot exceed total received quantity.")
            return
        cost = float(self.grn_cost.value())
        mrp = float(self.grn_mrp.value())
        sell = float(self.grn_sell.value())
        batch_no = self.grn_batch.text().strip()
        expiry = self.grn_expiry.text().strip()
        vendor_id = self.grn_vendor.currentData()
        inv_num = self.grn_inv.text().strip()
        sid = load_config().get("active_store_id")

        if kind == "POS":
            # Use the REAL backend inbound endpoint (creates PosItemBatch + sound/damaged + expiry!)
            payload = {
                "total_quantity": qty,
                "damaged_quantity": dmg,
                "total_price": round(cost * qty, 2) if cost > 0 else 0,
                "mrp": mrp if mrp > 0 else None,
                "selling_price": sell if sell > 0 else None,
                "vendor_id": vendor_id,
                "invoice_number": inv_num,
                "batch_number": batch_no,
                "expiry_date": expiry or None,
            }
            run_async(
                api.post,
                on_success=lambda res: (
                    show_info(self, "GRN Stock Received", str((res or {}).get("message") or f"Received {qty - dmg:g} sound units into stock.")),
                    self.grn_inv.clear(),
                    self.grn_batch.clear(),
                    self.grn_expiry.clear(),
                    self.grn_dmg.setValue(0),
                    self.on_show(),
                ),
                on_error=lambda m: show_error(self, "GRN Receive Failed", m),
                path=f"/pos/items/{it['id']}/inbound/",
                json_body=payload,
            )
            return

        # Full backend 2-stage dock GRN receiving for catalog products
        payload = {
            "store_id": sid,
            "vendor_id": vendor_id,
            "distributor_invoice_number": inv_num,
            "items": [{
                "product_id": it.get("product") or it.get("id"),
                "received_quantity": qty,
                "damaged_quantity": dmg,
                "purchase_price": cost,
                "mrp": mrp,
                "selling_price": sell if sell > 0 else None,
                "batch_number": batch_no,
                "expiry_date": expiry or None,
            }],
        }
        run_async(
            api.post,
            on_success=lambda _: (show_info(self, "GRN Committed", f"Received {qty:g} units into inbound dock / stock."), self.grn_inv.clear(), self.on_show()),
            on_error=lambda m: show_error(self, "GRN Error", m),
            path="/inventory/procurement/receive-dock/",
            json_body=payload,
        )

    def _render_stock(self):
        q = self.search_in.text().strip().lower()
        low_only = self.low_cb.isChecked()
        filtered = []
        for r, is_pos in self.stock_rows:
            name = str(r.get("name") if is_pos else (r.get("product_name") or r.get("name") or ""))
            bc = str(r.get("barcode") or r.get("product_barcode") or r.get("sku") or r.get("product_sku") or "")
            qty = float(r.get("stock_quantity") if is_pos else (r.get("on_hand") if r.get("on_hand") is not None else (r.get("quantity") or 0)))
            if q and q not in name.lower() and q not in bc.lower():
                continue
            if low_only and qty > 5:
                continue
            filtered.append((r, is_pos, name, bc, qty))
        self.stock_tbl.setUpdatesEnabled(False)
        try:
            self.stock_tbl.setRowCount(len(filtered))
            for i, (r, is_pos, name, bc, qty) in enumerate(filtered):
                st = "OUT" if qty <= 0 else ("LOW" if qty <= 5 else "OK")
                scol = "#DC2626" if st == "OUT" else ("#D97706" if st == "LOW" else "#059669")
                unit = str(r.get("unit") or "").strip()
                qty_txt = f"{round(qty, 3):g}" + (f" {unit}" if unit and qty > 0 else "")
                set_cell(self.stock_tbl, i, 0, name, bold=True, user_data=(r, is_pos))
                set_cell(self.stock_tbl, i, 1, bc or "—")
                set_cell(self.stock_tbl, i, 2, "Store Stock" if is_pos else "Warehouse")
                set_cell(self.stock_tbl, i, 3, qty_txt, align_right=True, bold=True, color=scol)
                set_cell(self.stock_tbl, i, 4, fmt_inr(r.get("purchase_cost") or r.get("purchase_price") or r.get("cost_price") or 0), align_right=True)
                set_cell(self.stock_tbl, i, 5, fmt_inr(r.get("selling_price") or r.get("price") or 0), align_right=True)
                set_cell(self.stock_tbl, i, 6, st, color=scol, bold=True)
        finally:
            self.stock_tbl.setUpdatesEnabled(True)

    def _on_putaway(self, data):
        rows = unwrap_list(data)
        self.putaway_tbl.setRowCount(len(rows))
        for i, p in enumerate(rows):
            set_cell(self.putaway_tbl, i, 0, str(p.get("grn_item_id") or p.get("id") or ""))
            set_cell(self.putaway_tbl, i, 1, p.get("product_name") or "—", bold=True)
            set_cell(self.putaway_tbl, i, 2, p.get("batch_number") or "—")
            set_cell(self.putaway_tbl, i, 3, str(p.get("quantity") or p.get("received_quantity") or 0), align_right=True)
            set_cell(self.putaway_tbl, i, 4, p.get("status") or "STAGED", bold=True)

    def _on_movs(self, data):
        movs = unwrap_list(data)
        self.mov_tbl.setUpdatesEnabled(False)
        try:
            self.mov_tbl.setRowCount(len(movs))
            for i, m in enumerate(movs):
                q = float(m.get("quantity_change") or m.get("quantity") or 0)
                ts = str(m.get("timestamp") or m.get("created_at") or "")[:16].replace("T", " ")
                set_cell(self.mov_tbl, i, 0, ts)
                set_cell(self.mov_tbl, i, 1, m.get("product_name") or str(m.get("product") or ""))
                set_cell(self.mov_tbl, i, 2, m.get("movement_type") or "—", bold=True)
                set_cell(self.mov_tbl, i, 3, f"{q:+g}", align_right=True, color="#059669" if q >= 0 else "#DC2626", bold=True)
                set_cell(self.mov_tbl, i, 4, m.get("reference_id") or "—")
                set_cell(self.mov_tbl, i, 5, m.get("note") or "")
        finally:
            self.mov_tbl.setUpdatesEnabled(True)

    def _on_batches(self, data):
        self._batches_raw = unwrap_list(data)
        self._render_expiry()

    def _render_expiry(self):
        from datetime import date
        flt = self.exp_filter.currentText()
        today = date.today()
        items = []
        for b in self._batches_raw:
            exp = str(b.get("expiry_date") or "")[:10]
            if not exp:
                continue
            items.append((b.get("product_name") or "Batch Item", b.get("batch_number") or "—", "Batch", float(b.get("quantity") or 0), exp))
        for r, is_pos in self.stock_rows:
            if not is_pos:
                continue
            item_batches = r.get("batches") or []
            if item_batches:
                for b in item_batches:
                    exp = str(b.get("expiry_date") or "")[:10]
                    if exp:
                        items.append((r.get("name") or "POS Item", b.get("batch_number") or "—", "POS Batch", float(b.get("quantity") or 0), exp))
            else:
                exp = str(r.get("expiry_date") or "")[:10]
                if exp:
                    items.append((r.get("name") or "POS Item", r.get("barcode") or "—", "POS Item", float(r.get("stock_quantity") or 0), exp))

        rows = []
        for name, ref, src, qty, exp in items:
            try:
                days = (date.fromisoformat(exp) - today).days
            except Exception:
                continue
            if flt == "Expired Only" and days >= 0:
                continue
            if flt == "Expiring ≤ 30 Days" and not (0 <= days <= 30):
                continue
            rows.append((name, ref, src, qty, exp, days))
        rows.sort(key=lambda x: x[5])
        self.exp_tbl.setUpdatesEnabled(False)
        try:
            self.exp_tbl.setRowCount(len(rows))
            for i, (name, ref, src, qty, exp, days) in enumerate(rows):
                status = "EXPIRED" if days < 0 else ("EXPIRING" if days <= 30 else "OK")
                col = "#DC2626" if days < 0 else ("#D97706" if days <= 30 else "#059669")
                set_cell(self.exp_tbl, i, 0, name, bold=True)
                set_cell(self.exp_tbl, i, 1, ref)
                set_cell(self.exp_tbl, i, 2, src)
                set_cell(self.exp_tbl, i, 3, f"{qty:g}", align_right=True)
                set_cell(self.exp_tbl, i, 4, exp, color=col, bold=True)
                set_cell(self.exp_tbl, i, 5, f"{days}d", align_right=True, color=col, bold=True)
                set_cell(self.exp_tbl, i, 6, status, color=col, bold=True)
        finally:
            self.exp_tbl.setUpdatesEnabled(True)

    def _adjust_selected(self):
        row = self.stock_tbl.currentRow()
        if row < 0:
            show_info(self, "Select Item", "Select a stock row first.")
            return
        pair = self.stock_tbl.item(row, 0).data(Qt.ItemDataRole.UserRole)
        if pair and AdjustStockDialog(self, pair[0], is_pos_item=pair[1]).exec():
            self.on_show()
