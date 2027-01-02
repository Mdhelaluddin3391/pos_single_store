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
    confirm,
    make_btn,
    make_kpi_card,
    make_page_header,
    make_table,
    make_table_search,
    prompt_text,
    set_cell,
    show_error,
    show_info,
    unwrap_list,
)
from ..widgets.manager_pin_dialog import ManagerPinDialog
from ..workers import run_async


class AdjustStockDialog(FreeDialog):
    def __init__(self, parent, item: dict, is_pos_item: bool = False):
        super().__init__(parent)
        self.item = item
        self.is_pos_item = is_pos_item
        self.setWindowTitle(f"Adjust Stock — {item.get('product_name') or item.get('name') or 'Item'}")
        self.setFixedWidth(440)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 20, 20, 20)
        lay.setSpacing(12)
        cur_qty = float(
            item.get("stock_quantity") if is_pos_item else (
                item.get("on_hand") if item.get("on_hand") is not None else (item.get("quantity") or 0)
            )
        )
        lay.addWidget(QLabel(f"Current On-Hand Stock: <b>{cur_qty:g}</b>"))

        form = QFormLayout()
        self.adj_type = QComboBox()
        self.adj_type.addItem("Exact Count (Set Stock)", "SET")
        self.adj_type.addItem("Add Stock (+)", "IN")
        self.adj_type.addItem("Damage / Shrinkage Write-Off (−)", "DAMAGE")
        form.addRow("Action:", self.adj_type)
        self.qty_spin = QDoubleSpinBox(); self.qty_spin.setRange(0, 999999); self.qty_spin.setDecimals(3); self.qty_spin.setValue(cur_qty)
        form.addRow("Quantity:", self.qty_spin)
        self.reason_cb = QComboBox()
        self.reason_cb.addItems(["CYCLE_COUNT", "DAMAGE", "EXPIRED", "SHRINKAGE", "FOUND_STOCK", "CORRECTION"])
        form.addRow("Reason Code:", self.reason_cb)
        self.note_in = QLineEdit(); self.note_in.setPlaceholderText("Mandatory audit note / invoice ref")
        form.addRow("Audit Note:", self.note_in)
        lay.addLayout(form)

        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(make_btn("Cancel", "", self.reject))
        self.apply_btn = make_btn("Apply Adjustment", "PrimaryBtn", self._save)
        row.addWidget(self.apply_btn)
        lay.addLayout(row)

    def _save(self):
        cur = float(
            self.item.get("stock_quantity") if self.is_pos_item else (
                self.item.get("on_hand") if self.item.get("on_hand") is not None else (self.item.get("quantity") or 0)
            )
        )
        val = float(self.qty_spin.value())
        act = str(self.adj_type.currentData() or "SET")
        reason = self.reason_cb.currentText()
        note = self.note_in.text().strip()
        new_qty = cur + val if act == "IN" else (max(0.0, cur - val) if act == "DAMAGE" else val)
        item_id = self.item.get("id")

        # Manager PIN check for non-manager write-offs
        user = load_config().get("user") or {}
        is_mgr = bool(user.get("is_superuser") or str(user.get("role") or "").upper() in ("ADMIN", "CEO", "MANAGER"))
        if new_qty < cur and not is_mgr:
            pin_dlg = ManagerPinDialog(
                self,
                action="STOCK_WRITE_OFF",
                summary=f"Reduce stock of '{self.item.get('product_name') or self.item.get('name')}' from {cur:g} to {new_qty:g} ({reason}).",
                store_id=load_config().get("active_store_id"),
            )
            if not pin_dlg.exec() or not pin_dlg.override_token:
                return

        self.apply_btn.setEnabled(False)

        def run():
            if self.is_pos_item:
                if act == "DAMAGE":
                    return api.post(f"/pos/items/{item_id}/cycle_count/", json_body={"action": "DAMAGE", "quantity": val, "notes": f"[{reason}] {note}".strip()})
                return api.post(f"/pos/items/{item_id}/cycle_count/", json_body={"action": "CYCLE_COUNT_EXACT", "quantity": new_qty, "notes": f"[{reason}] {note}".strip()})
            return api.patch(f"/admin/inventory/{item_id}/", json_body={"on_hand": new_qty, "notes": f"[{reason}] {note}".strip()})

        run_async(
            run,
            on_success=lambda _: (show_info(self, "Stock Updated", f"Stock updated from {cur:g} to {new_qty:g} ({reason})."), self.accept()),
            on_error=lambda m: (self.apply_btn.setEnabled(True), show_error(self, "Update Failed", m)),
        )


class InventoryModule(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.stock_rows: list[tuple[dict, bool]] = []
        self.vendors: list[dict] = []
        self.catalog_items: list[dict] = []
        self._grn_lines: list[dict] = []
        self._open_pos: list[dict] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 16)
        root.setSpacing(14)

        hdr, actions = make_page_header(
            "Inventory & Inbound",
            "Live stock levels, GRN dock receiving, put-away queue, blind stocktake & bulk repack",
        )
        actions.addWidget(make_btn("Adjust Selected", "PrimaryBtn", self._adjust_selected))
        actions.addWidget(make_btn("Repack / Break Bulk", "", self._open_repack_dialog))
        actions.addWidget(make_btn("Import Opening CSV…", "", self._import_opening_stock_csv))
        actions.addWidget(make_btn("Print GRN Voucher", "", self._print_last_grn_voucher, icon_name="receipt"))
        actions.addWidget(make_btn("Refresh", "", self.on_show, icon_name="refresh"))
        root.addLayout(hdr)
        self._last_grn_snapshot: dict | None = None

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
        grn_card.setObjectName("FlatPane")
        g_lay = QVBoxLayout(grn_card)
        g_lay.setContentsMargins(6, 6, 6, 6)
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
        self.grn_po_cb = QComboBox()
        self.grn_po_cb.addItem("— Direct Inward (No Purchase Order) —", None)
        form.addRow("Link Purchase Order (optional):", self.grn_po_cb)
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
        grn_btns.addWidget(make_btn("+ Add Line to Multi-Line GRN", "", self._add_grn_line, icon_name="plus"))
        grn_btns.addWidget(make_btn("Clear Lines", "", self._clear_grn_lines))
        grn_btns.addStretch()
        self.grn_commit_btn = make_btn("Commit Stock Inward (GRN)", "PrimaryBtn", self._submit_grn, icon_name="check")
        grn_btns.addWidget(self.grn_commit_btn)
        g_lay.addLayout(grn_btns)

        self.grn_lines_tbl = make_table(["Item", "Total Qty", "Damaged", "Unit Cost", "MRP", "Batch / Expiry"], stretch_cols=[0], row_height=30)
        self.grn_lines_tbl.setMaximumHeight(160)
        self.grn_lines_tbl.hide()
        g_lay.addWidget(self.grn_lines_tbl)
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
        pa_bar.addWidget(make_btn("Complete Put-Away", "PrimaryBtn", self._complete_selected_putaway, icon_name="check"))
        pa_bar.addWidget(make_btn("Auto-Generate Bins", "SuccessBtn", self._open_bulk_bin_gen, icon_name="plus"))
        l3.addLayout(pa_bar)
        self.putaway_tbl = make_table(
            ["GRN Item", "Product", "Batch", "Qty", "Status"],
            stretch_cols=[1],
        )
        self.putaway_tbl.doubleClicked.connect(lambda _: self._complete_selected_putaway())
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
        self.exp_hide_zero = QCheckBox("Hide 0-Qty")
        self.exp_hide_zero.setChecked(True)
        self.exp_hide_zero.toggled.connect(lambda _: self._render_expiry())
        ef.addWidget(self.exp_hide_zero)
        ef.addWidget(make_btn("Sweep Expired Shelf Stock", "DangerBtn", self._sweep_expired))
        ef.addStretch()
        l5.addLayout(ef)
        l5.addWidget(self.exp_tbl, 1)
        self.tabs.addTab(t5, "Expiry && Batches")
        self._batches_raw: list[dict] = []

        # Tab 6: Physical Stock Audit (Blind Cycle Count Workbench + Auto-Saved Draft)
        t6 = QWidget()
        l6 = QVBoxLayout(t6)
        l6.setContentsMargins(14, 14, 14, 14)
        l6.setSpacing(8)
        cc_top = QHBoxLayout()
        cc_top.setSpacing(8)
        self.cc_blind_cb = QCheckBox("Blind Count Mode (hide system stock until reveal)")
        self.cc_blind_cb.setChecked(True)
        self.cc_blind_cb.toggled.connect(self._render_cycle_draft)
        self.cc_scan_in = QLineEdit()
        self.cc_scan_in.setPlaceholderText("Scan barcode / SKU to add to physical count…")
        self.cc_scan_in.returnPressed.connect(self._cc_add_scan)
        self.cc_qty_in = QDoubleSpinBox()
        self.cc_qty_in.setRange(0.0, 999999.0)
        self.cc_qty_in.setDecimals(3)
        self.cc_qty_in.setValue(1.0)
        self.cc_qty_in.setFixedWidth(96)
        cc_top.addWidget(self.cc_blind_cb)
        cc_top.addWidget(self.cc_scan_in, 1)
        cc_top.addWidget(QLabel("Counted Qty:"))
        cc_top.addWidget(self.cc_qty_in)
        cc_top.addWidget(make_btn("+ Add Count", "PrimaryBtn", self._cc_add_scan))
        cc_top.addWidget(make_btn("Commit Audit Counts", "SuccessBtn", self._commit_cycle_draft))
        cc_top.addWidget(make_btn("Clear Draft", "", self._clear_cycle_draft))
        l6.addLayout(cc_top)

        self.cc_var_lbl = QLabel("Physical Stocktake Draft: 0 items · Draft auto-saves locally on every scan.")
        self.cc_var_lbl.setStyleSheet("font-size: 12px; font-weight: 700; color: #93C5FD;")
        l6.addWidget(self.cc_var_lbl)

        self.cc_draft_tbl = make_table(
            ["Item", "Barcode", "System Qty", "Counted Qty", "Variance Qty", "Variance ₹"],
            stretch_cols=[0],
            row_height=32,
        )
        l6.addWidget(self.cc_draft_tbl, 1)

        self.cc_tbl = make_table(["Audit ID", "Date", "Created By", "Status", "Notes"], stretch_cols=[4])
        cc_bar = QHBoxLayout()
        cc_bar.addWidget(make_table_search(self.cc_tbl, "Search past server audits…"), 1)
        cc_bar.addStretch()
        cc_bar.addWidget(make_btn("+ Server Audit Session", "", self._start_cycle_count))
        l6.addLayout(cc_bar)
        l6.addWidget(self.cc_tbl, 1)
        self._cc_draft: list[dict] = []
        self._load_cycle_draft()
        self.tabs.addTab(t6, "Cycle Count / Audit")
        self._apply_feature_flags()
        subscribe_settings_change(self._apply_feature_flags)

    def _cc_draft_path(self):
        from ..config import get_app_data_dir
        sid = load_config().get("active_store_id") or "default"
        return get_app_data_dir() / f"cycle_count_draft_{sid}.json"

    def _load_cycle_draft(self):
        import json
        p = self._cc_draft_path()
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    self._cc_draft = data
            except Exception:
                self._cc_draft = []
        self._render_cycle_draft()

    def _save_cycle_draft(self):
        import json
        try:
            self._cc_draft_path().write_text(json.dumps(self._cc_draft, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _cc_add_scan(self):
        q = self.cc_scan_in.text().strip().lower()
        if not q:
            return
        self.cc_scan_in.clear()
        match = next(
            (
                it for it in getattr(self, "stock_rows", [])
                if str(it.get("barcode") or "").lower() == q
                or str(it.get("sku") or "").lower() == q
                or q in str(it.get("name") or it.get("product_name") or "").lower()
            ),
            None,
        )
        if not match:
            show_error(self, "Item Not Found", f"No stock item matched '{q}'. Refresh Stock Levels first.")
            return
        counted = float(self.cc_qty_in.value())
        sys_q = float(match.get("stock_quantity") or match.get("on_hand") or 0)
        cost = float(match.get("purchase_cost") or match.get("cost_price") or 0)
        item_id = match.get("pos_item_id") or match.get("id")
        is_pos = bool(match.get("is_pos_item") or match.get("source") == "pos" or match.get("pos_item_id"))
        existing = next((r for r in self._cc_draft if r.get("item_id") == item_id and r.get("is_pos") == is_pos), None)
        if existing:
            existing["counted_qty"] = counted
            existing["system_qty"] = sys_q
        else:
            self._cc_draft.append({
                "item_id": item_id,
                "is_pos": is_pos,
                "name": match.get("name") or match.get("product_name") or "Item",
                "barcode": match.get("barcode") or match.get("sku") or "",
                "system_qty": sys_q,
                "counted_qty": counted,
                "cost": cost,
            })
        self._save_cycle_draft()
        self._render_cycle_draft()
        self.cc_scan_in.setFocus()

    def _render_cycle_draft(self):
        blind = self.cc_blind_cb.isChecked()
        self.cc_draft_tbl.setRowCount(len(self._cc_draft))
        tot_var_val = 0.0
        for i, r in enumerate(self._cc_draft):
            sys_q = float(r.get("system_qty") or 0)
            cnt_q = float(r.get("counted_qty") or 0)
            diff = round(cnt_q - sys_q, 3)
            var_val = round(diff * float(r.get("cost") or 0), 2)
            tot_var_val += var_val
            set_cell(self.cc_draft_tbl, i, 0, r.get("name") or "—", bold=True)
            set_cell(self.cc_draft_tbl, i, 1, r.get("barcode") or "—")
            set_cell(self.cc_draft_tbl, i, 2, "Hidden (Blind)" if blind else f"{sys_q:g}", align_right=True)
            set_cell(self.cc_draft_tbl, i, 3, f"{cnt_q:g}", align_right=True, bold=True)
            set_cell(self.cc_draft_tbl, i, 4, "—" if blind else f"{diff:+g}", align_right=True, color=None if blind else ("#4ADE80" if diff >= 0 else "#F87171"))
            set_cell(self.cc_draft_tbl, i, 5, "—" if blind else fmt_inr(var_val), align_right=True)
        self.cc_var_lbl.setText(
            f"Physical Stocktake Draft: {len(self._cc_draft)} item(s)  ·  "
            + ("Blind Mode ON (uncheck to reveal variance)" if blind else f"Net Variance Value: {fmt_inr(tot_var_val)}")
        )

    def _clear_cycle_draft(self):
        self._cc_draft = []
        self._save_cycle_draft()
        self._render_cycle_draft()

    def _commit_cycle_draft(self):
        if not self._cc_draft:
            show_info(self, "Empty Draft", "Scan at least one item before committing.")
            return
        from ..widgets.manager_pin_dialog import request_manager_pin
        pin = request_manager_pin(self, f"Commit physical stocktake ({len(self._cc_draft)} items)")
        if not pin:
            return
        rows = list(self._cc_draft)

        def _commit_all():
            done, errs = 0, []
            for r in rows:
                try:
                    if r.get("is_pos"):
                        api.post(
                            f"/pos/items/{r['item_id']}/cycle_count/",
                            json_body={"action": "CYCLE_COUNT_EXACT", "quantity": float(r["counted_qty"]), "reason": "PHYSICAL_STOCKTAKE", "manager_pin": pin},
                        )
                    else:
                        api.post(
                            f"/inventory/inventory/{r['item_id']}/adjust/",
                            json_body={"action": "CYCLE_COUNT_EXACT", "quantity": float(r["counted_qty"]), "reason": "PHYSICAL_STOCKTAKE", "manager_pin": pin},
                        )
                    done += 1
                except Exception as exc:
                    errs.append(f"{r.get('name')}: {exc}")
            return done, errs

        def _after(res):
            done, errs = res
            if not errs:
                self._clear_cycle_draft()
                show_info(self, "Stocktake Committed", f"Updated physical counts for {done} item(s).")
            else:
                show_error(self, "Partial Commit", f"Updated {done} item(s). {len(errs)} error(s):\n" + "\n".join(errs[:5]))
            self.on_show()

        run_async(_commit_all, on_success=_after, on_error=lambda m: show_error(self, "Commit Failed", m))

    def _open_repack_dialog(self):
        """Bulk-to-Retail Repackaging / Break Bulk workbench (e.g. 1x50kg Sack -> 50x1kg Retail Packs)."""
        rows = list(getattr(self, "stock_rows", []))
        if len(rows) < 2:
            show_info(self, "Repack / Break Bulk", "Load at least 2 stock items first (source bulk item & target retail item).")
            return
        dlg = FreeDialog(self)
        dlg.setWindowTitle("Bulk-to-Retail Repackaging / Break Bulk")
        dlg.setFixedWidth(520)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)
        form = QFormLayout()
        src_cb = QComboBox(); dst_cb = QComboBox()
        for it in rows[:400]:
            lbl = f"{it.get('name') or it.get('product_name')} (Stock: {float(it.get('stock_quantity') or it.get('on_hand') or 0):g})"
            src_cb.addItem(lbl, it)
            dst_cb.addItem(lbl, it)
        src_qty = QDoubleSpinBox(); src_qty.setRange(0.001, 99999.0); src_qty.setDecimals(3); src_qty.setValue(1.0)
        dst_qty = QDoubleSpinBox(); dst_qty.setRange(0.001, 99999.0); dst_qty.setDecimals(3); dst_qty.setValue(10.0)
        form.addRow("Bulk Source Item:", src_cb)
        form.addRow("Source Qty to Break:", src_qty)
        form.addRow("Target Retail Item:", dst_cb)
        form.addRow("Net Retail Yield Qty:", dst_qty)
        lay.addLayout(form)
        br = QHBoxLayout(); br.addStretch()
        br.addWidget(make_btn("Cancel", "", dlg.reject))
        go_btn = make_btn("Execute Repack", "PrimaryBtn", lambda: _run_repack())
        br.addWidget(go_btn)
        lay.addLayout(br)

        def _run_repack():
            s_it, d_it = src_cb.currentData(), dst_cb.currentData()
            if not s_it or not d_it or s_it.get("id") == d_it.get("id"):
                show_error(dlg, "Validation", "Select two different items (source bulk and target retail).")
                return
            go_btn.setEnabled(False)
            sq = float(src_qty.value()); dq = float(dst_qty.value())
            s_cur = float(s_it.get("stock_quantity") or s_it.get("on_hand") or 0)
            s_cost = float(s_it.get("purchase_cost") or s_it.get("cost_price") or 0)
            unit_cost = round((sq * s_cost) / dq, 2) if dq > 0 and s_cost > 0 else float(d_it.get("purchase_cost") or 0)

            def _do():
                s_id = s_it.get("pos_item_id") or s_it.get("id")
                d_id = d_it.get("pos_item_id") or d_it.get("id")
                api.post(f"/pos/items/{s_id}/cycle_count/", json_body={"action": "CYCLE_COUNT_EXACT", "quantity": max(0.0, round(s_cur - sq, 3)), "reason": "REPACK_OUT"})
                api.post(f"/pos/items/{d_id}/inbound/", json_body={"total_quantity": dq, "damaged_quantity": 0, "total_price": round(unit_cost * dq, 2), "mrp": float(d_it.get("mrp") or d_it.get("selling_price") or 0)})
                return True

            run_async(
                _do,
                on_success=lambda _: (show_info(dlg, "Repack Complete", f"Broke {sq:g} of '{s_it.get('name')}' into {dq:g} of '{d_it.get('name')}'."), dlg.accept(), self.on_show()),
                on_error=lambda m: (go_btn.setEnabled(True), show_error(dlg, "Repack Failed", m)),
            )

        dlg.exec()

    def _import_opening_stock_csv(self):
        import csv
        from PySide6.QtWidgets import QFileDialog
        path, _ = QFileDialog.getOpenFileName(self, "Import Opening Stock CSV (barcode,quantity,purchase_cost,mrp,expiry_date)", "", "CSV Files (*.csv)")
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8-sig") as fh:
                parsed = list(csv.DictReader(fh))
        except Exception as exc:
            show_error(self, "CSV Error", str(exc))
            return
        if not parsed:
            show_info(self, "Empty CSV", "No rows found in the selected CSV file.")
            return
        by_code = {str(it.get("barcode") or it.get("sku") or "").strip().lower(): it for it in getattr(self, "stock_rows", [])}

        def _run_imp():
            ok_cnt, errs = 0, []
            for idx, row in enumerate(parsed, 2):
                code = str(row.get("barcode") or row.get("sku") or "").strip().lower()
                qty = float(row.get("quantity") or 0)
                if not code or qty <= 0:
                    continue
                it = by_code.get(code)
                if not it:
                    errs.append(f"Row {idx}: barcode '{code}' not found")
                    continue
                cost = float(row.get("purchase_cost") or it.get("purchase_cost") or 0)
                mrp = float(row.get("mrp") or it.get("mrp") or 0)
                exp = str(row.get("expiry_date") or "").strip() or None
                try:
                    pid = it.get("pos_item_id") or it.get("id")
                    api.post(f"/pos/items/{pid}/inbound/", json_body={"total_quantity": qty, "damaged_quantity": 0, "total_price": round(qty * cost, 2), "mrp": mrp, "expiry_date": exp})
                    ok_cnt += 1
                except Exception as exc:
                    errs.append(f"Row {idx} ({code}): {exc}")
            return ok_cnt, errs

        run_async(
            _run_imp,
            on_success=lambda r: (
                show_info(self, "Opening Stock Imported", f"Imported {r[0]} item(s)." + (f"\nErrors ({len(r[1])}):\n" + "\n".join(r[1][:6]) if r[1] else "")),
                self.on_show(),
            ),
            on_error=lambda m: show_error(self, "Import Failed", m),
        )

    def _print_last_grn_voucher(self):
        from ..document_printer import open_grn_voucher_dialog
        snap = self._last_grn_snapshot
        if not snap:
            # Build a quick voucher from currently staged GRN table if user hasn't posted one this session
            items = []
            for it in getattr(self, "_grn_lines", []) or []:
                items.append({
                    "product_name": it.get("name"),
                    "batch_number": it.get("batch_number") or "—",
                    "expiry_date": it.get("expiry_date") or "—",
                    "received_quantity": it.get("qty") or it.get("quantity") or 0,
                    "damaged_quantity": it.get("damaged") or 0,
                    "mrp": it.get("mrp") or 0,
                    "purchase_price": it.get("unit_cost") or 0,
                })
            if not items:
                show_info(self, "GRN Voucher", "Post or add items to a GRN in the 'Inbound / GRN Receive' tab first.")
                return
            snap = {"grn_number": "DRAFT-GRN", "items": items}
        open_grn_voucher_dialog(snap, store=load_config().get("active_store"), parent=self)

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
        run_async(api.get, on_success=self._on_open_pos, on_error=lambda _: None, path="/inventory/procurement/po/", params={"store_id": sid} if sid else None)

    def _on_open_pos(self, data):
        rows = [p for p in unwrap_list(data) if str(p.get("status") or "").upper() in ("CONFIRMED", "DISPATCHED_WHATSAPP", "PARTIALLY_RECEIVED")]
        self._open_pos = rows
        self.grn_po_cb.blockSignals(True)
        self.grn_po_cb.clear()
        self.grn_po_cb.addItem("— Direct Inward (No Purchase Order) —", None)
        for p in rows:
            self.grn_po_cb.addItem(f"{p.get('po_number')}  ·  {p.get('vendor_name') or 'Vendor'} ({p.get('status')})", p.get("id"))
        self.grn_po_cb.blockSignals(False)

    def _add_grn_line(self):
        data = self.grn_item.currentData()
        if not data:
            return
        kind, it = data
        qty = float(self.grn_qty.value())
        dmg = float(self.grn_dmg.value())
        if dmg > qty:
            show_error(self, "Validation", "Damaged quantity cannot exceed total received quantity.")
            return
        self._grn_lines.append({
            "kind": kind,
            "item": it,
            "name": str(it.get("name") or it.get("product_name") or "Item"),
            "qty": qty,
            "dmg": dmg,
            "cost": float(self.grn_cost.value()),
            "mrp": float(self.grn_mrp.value()),
            "sell": float(self.grn_sell.value()),
            "batch": self.grn_batch.text().strip(),
            "expiry": self.grn_expiry.text().strip(),
        })
        self._render_grn_lines()

    def _clear_grn_lines(self):
        self._grn_lines.clear()
        self._render_grn_lines()

    def _render_grn_lines(self):
        self.grn_lines_tbl.setVisible(bool(self._grn_lines))
        self.grn_lines_tbl.setRowCount(len(self._grn_lines))
        for i, ln in enumerate(self._grn_lines):
            set_cell(self.grn_lines_tbl, i, 0, ln["name"], bold=True)
            set_cell(self.grn_lines_tbl, i, 1, f"{ln['qty']:g}", align_right=True)
            set_cell(self.grn_lines_tbl, i, 2, f"{ln['dmg']:g}", align_right=True)
            set_cell(self.grn_lines_tbl, i, 3, fmt_inr(ln["cost"]), align_right=True)
            set_cell(self.grn_lines_tbl, i, 4, fmt_inr(ln["mrp"]), align_right=True)
            set_cell(self.grn_lines_tbl, i, 5, f"{ln['batch'] or 'Auto'} / {ln['expiry'] or '—'}")
        self.grn_commit_btn.setText(
            f"Commit {len(self._grn_lines)} GRN Line(s)" if self._grn_lines else "Commit Stock Inward (GRN)"
        )

    def _complete_selected_putaway(self):
        row = self.putaway_tbl.currentRow()
        if row < 0:
            show_info(self, "Select Item", "Select a staged GRN row in Put-Away Queue first.")
            return
        grn_item_id = self.putaway_tbl.item(row, 0).text().strip()
        prod_nm = self.putaway_tbl.item(row, 1).text().strip()
        qty_txt = self.putaway_tbl.item(row, 3).text().strip()
        bin_code, ok = prompt_text(self, "Complete Put-Away", f"Scan / enter target shelf Bin Barcode for {prod_nm} (Qty {qty_txt}):")
        if not ok or not bin_code.strip():
            return
        run_async(
            api.post,
            on_success=lambda r: (show_info(self, "Put-Away Done", str((r or {}).get("message") or "Stock moved to shelf bin and is now LIVE.")), self.on_show()),
            on_error=lambda m: show_error(self, "Put-Away Failed", m),
            path="/inventory/procurement/execute-putaway/",
            json_body={"grn_item_id": int(grn_item_id), "bin_barcode": bin_code.strip().upper(), "quantity": float(qty_txt or 1)},
        )

    def _sweep_expired(self):
        if not confirm(self, "Sweep Expired Stock", "Remove all unreserved expired shelf inventory and log DAMAGE movements?"):
            return
        sid = load_config().get("active_store_id")
        run_async(
            api.post,
            on_success=lambda r: (show_info(self, "Expired Sweep Complete", str((r or {}).get("message") or "Expired shelf stock swept.")), self.on_show()),
            on_error=lambda m: show_error(self, "Sweep Failed", m),
            path="/inventory/sweep_expired/",
            json_body={"store_id": sid} if sid else {},
        )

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
        self._render_expiry()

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
        vendor_id = self.grn_vendor.currentData()
        inv_num = self.grn_inv.text().strip()
        po_id = self.grn_po_cb.currentData() if hasattr(self, "grn_po_cb") else None
        sid = load_config().get("active_store_id")

        # Multi-line GRN mode when queued lines exist
        if self._grn_lines:
            lines = list(self._grn_lines)
            self.grn_commit_btn.setEnabled(False)

            def _commit_multi():
                pos_lines = [ln for ln in lines if ln["kind"] == "POS"]
                inv_lines = [ln for ln in lines if ln["kind"] != "POS"]
                done_cnt = 0
                for ln in pos_lines:
                    api.post(
                        f"/pos/items/{ln['item']['id']}/inbound/",
                        json_body={
                            "total_quantity": ln["qty"],
                            "damaged_quantity": ln["dmg"],
                            "total_price": round(ln["cost"] * ln["qty"], 2) if ln["cost"] > 0 else 0,
                            "mrp": ln["mrp"] if ln["mrp"] > 0 else None,
                            "selling_price": ln["sell"] if ln["sell"] > 0 else None,
                            "vendor_id": vendor_id,
                            "invoice_number": inv_num,
                            "batch_number": ln["batch"],
                            "expiry_date": ln["expiry"] or None,
                        },
                    )
                    done_cnt += 1
                if inv_lines:
                    api.post(
                        "/inventory/procurement/receive-dock/",
                        json_body={
                            "store_id": sid,
                            "vendor_id": vendor_id,
                            "po_id": po_id,
                            "distributor_invoice_number": inv_num,
                            "items": [
                                {
                                    "product_id": ln["item"].get("product") or ln["item"].get("id"),
                                    "received_quantity": ln["qty"],
                                    "damaged_quantity": ln["dmg"],
                                    "purchase_price": ln["cost"],
                                    "mrp": ln["mrp"],
                                    "selling_price": ln["sell"] if ln["sell"] > 0 else None,
                                    "batch_number": ln["batch"],
                                    "expiry_date": ln["expiry"] or None,
                                }
                                for ln in inv_lines
                            ],
                        },
                    )
                    done_cnt += len(inv_lines)
                return done_cnt

            run_async(
                _commit_multi,
                on_success=lambda n: (
                    self.grn_commit_btn.setEnabled(True),
                    self._clear_grn_lines(),
                    self.grn_inv.clear(),
                    show_info(self, "Multi-Line GRN Committed", f"Successfully received {n} item line(s) into stock."),
                    self.on_show(),
                ),
                on_error=lambda m: (self.grn_commit_btn.setEnabled(True), show_error(self, "GRN Commit Failed", m)),
            )
            return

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
                set_cell(self.stock_tbl, i, 2, "Counter Stock" if is_pos else "Main Stock")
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
        hide_zero = self.exp_hide_zero.isChecked() if hasattr(self, "exp_hide_zero") else True
        for name, ref, src, qty, exp in items:
            if hide_zero and qty <= 0:
                continue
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
