"""Enterprise Sales Bills, Invoice History & Returns/Exchange Inspection Wizard (Pure Qt 6).
Tailored strictly for Store POS (zero online dark-store KDS/dispatch bloat):
  • KPI Summary Strip (Bills, Total Sales, Discounts Granted, Credit Due)
  • Search (#ED-POS-…, invoice, customer, phone) + Date & Payment Filters
  • Discount % badge, Cashier tracking, Credit Due highlight, Double-click Reprint & A4 GST
  • Real Server-Side Pagination (25 / 50 / 100 rows per page) + CSV Export
"""
import csv
from datetime import date, datetime, timedelta
import re
import urllib.parse
import webbrowser

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..api_client import api
from ..config import fmt_inr, load_config
from ..widgets.common import (
    FreeDialog,
    confirm,
    make_btn,
    make_kpi_card,
    make_page_header,
    make_table,
    set_cell,
    show_error,
    show_info,
    unwrap_list,
)
from ..widgets.manager_pin_dialog import request_manager_pin
from ..widgets.receipt_dialog import ReceiptDialog
from ..workers import run_async


def _strip_bill_qr(raw: str) -> str:
    s = str(raw or "").strip()
    m = re.search(r"/bill/([^/?#]+)", s, flags=re.IGNORECASE)
    if m:
        s = m.group(1).strip()
    return s.lstrip("#").strip()


def _fmt_ist(ts: str) -> str:
    if not ts:
        return "—"
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        return dt.astimezone().strftime("%d %b %Y, %I:%M %p")
    except Exception:
        return str(ts)[:16].replace("T", " ")


def _safe_csv_cell(v):
    s = "" if v is None else str(v)
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


class ReturnExchangeDialog(FreeDialog):
    """Lookup original invoice -> inspect item condition (GOOD/DAMAGED) -> process RETURN/EXCHANGE."""

    def __init__(self, parent=None, prefill_invoice: str = ""):
        super().__init__(parent)
        self.setWindowTitle("New Customer Return / Exchange")
        self.setFixedWidth(560)
        self._order_data: dict | None = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)

        lr = QHBoxLayout()
        self.inv_in = QLineEdit(prefill_invoice)
        self.inv_in.setPlaceholderText("Enter or scan Invoice # / QR code (e.g. RS01-POS-…)")
        self.inv_in.returnPressed.connect(self._lookup)
        lr.addWidget(self.inv_in, 1)
        lr.addWidget(make_btn("Find Invoice", "PrimaryBtn", self._lookup))
        lay.addLayout(lr)

        self.info_lbl = QLabel("Search an invoice number to load eligible line items.")
        self.info_lbl.setWordWrap(True)
        self.info_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.info_lbl.setObjectName("MutedLabel")
        lay.addWidget(self.info_lbl)

        form = QFormLayout()
        form.setSpacing(8)
        self.item_cb = QComboBox()
        self.item_cb.currentIndexChanged.connect(self._on_item_changed)
        self.qty_in = QSpinBox()
        self.qty_in.setRange(1, 999)
        self.action_cb = QComboBox()
        self.action_cb.addItem("Return & Refund", "RETURN")
        self.action_cb.addItem("Exchange Item", "EXCHANGE")
        self.cond_cb = QComboBox()
        self.cond_cb.addItem("GOOD — Restock to sellable inventory", "GOOD")
        self.cond_cb.addItem("DAMAGED / Expired — Do not restock", "DAMAGED")
        self.refund_mode_cb = QComboBox()
        self.refund_mode_cb.addItem("Original Payment Mode", "ORIGINAL")
        self.refund_mode_cb.addItem("Cash Refund (from Drawer)", "CASH")
        self.refund_mode_cb.addItem("UPI Refund", "UPI")
        self.refund_mode_cb.addItem("Store Credit / Pay Later Adjust", "STORE_CREDIT")
        self.reason_in = QLineEdit()
        self.reason_in.setPlaceholderText("e.g. Damaged pack, wrong item, expired")
        self.refund_lbl = QLabel("₹0.00")
        self.refund_lbl.setStyleSheet("font-size: 15px; font-weight: 800; color: #4ADE80;")

        form.addRow("Line Item:", self.item_cb)
        form.addRow("Return Quantity:", self.qty_in)
        form.addRow("Action:", self.action_cb)
        form.addRow("Inspection Condition:", self.cond_cb)
        form.addRow("Refund Mode:", self.refund_mode_cb)
        form.addRow("Reason / Note:", self.reason_in)
        form.addRow("Est. Refund Value:", self.refund_lbl)
        lay.addLayout(form)
        self.qty_in.valueChanged.connect(lambda _: self._update_refund_est())
        self._submitting = False
        self._return_cart: list[dict] = []

        cart_bar = QHBoxLayout()
        self.add_cart_btn = make_btn("+ Add Item to Return Cart", "", self._add_to_return_cart)
        self.add_cart_btn.setEnabled(False)
        cart_bar.addWidget(self.add_cart_btn)
        cart_bar.addStretch()
        self.cart_total_lbl = QLabel("Return Cart: 0 items")
        self.cart_total_lbl.setStyleSheet("font-size: 11.5px; font-weight: 700; color: #93C5FD;")
        cart_bar.addWidget(self.cart_total_lbl)
        lay.addLayout(cart_bar)

        self.cart_tbl = make_table(["Item", "Qty", "Action", "Cond", "Est. Refund"], stretch_cols=[0], row_height=28)
        self.cart_tbl.setMaximumHeight(110)
        lay.addWidget(self.cart_tbl)

        btns = QHBoxLayout()
        btns.addStretch()
        btns.addWidget(make_btn("Cancel", "", self.reject))
        self.proc_btn = make_btn("Process Return / Exchange", "SuccessBtn", self._process)
        self.proc_btn.setEnabled(False)
        btns.addWidget(self.proc_btn)
        lay.addLayout(btns)

        if prefill_invoice:
            self._lookup()

    def _add_to_return_cart(self):
        it = self.item_cb.currentData()
        if not isinstance(it, dict):
            return
        qty = int(self.qty_in.value())
        entry = {
            "item_id": it.get("id"),
            "product_name": it.get("product_name") or "Item",
            "quantity": qty,
            "action": self.action_cb.currentData(),
            "condition": self.cond_cb.currentData(),
            "refund_mode": self.refund_mode_cb.currentData(),
            "reason": self.reason_in.text().strip() or "Customer return",
            "refund_amount": round(float(it.get("price_paid_per_unit") or 0) * qty, 2),
        }
        self._return_cart = [c for c in self._return_cart if c["item_id"] != entry["item_id"]]
        self._return_cart.append(entry)
        self.cart_tbl.setRowCount(len(self._return_cart))
        tot = 0.0
        for i, c in enumerate(self._return_cart):
            tot += c["refund_amount"]
            set_cell(self.cart_tbl, i, 0, c["product_name"], bold=True)
            set_cell(self.cart_tbl, i, 1, str(c["quantity"]), align_right=True)
            set_cell(self.cart_tbl, i, 2, c["action"])
            set_cell(self.cart_tbl, i, 3, c["condition"])
            set_cell(self.cart_tbl, i, 4, fmt_inr(c["refund_amount"]), align_right=True)
        self.cart_total_lbl.setText(f"Return Cart: {len(self._return_cart)} item(s) · {fmt_inr(tot)}")

    def _lookup(self):
        q = _strip_bill_qr(self.inv_in.text())
        if not q:
            return
        self.inv_in.setText(q)
        run_async(
            api.get,
            on_success=self._on_found,
            on_error=lambda m: (self.info_lbl.setText(f"Not found: {m}"), self.proc_btn.setEnabled(False)),
            path="/orders/customer_returns/lookup/",
            params={"query": q},
        )

    def _on_found(self, data):
        if not isinstance(data, dict):
            return
        self._order_data = data
        items = data.get("items") or []
        self.info_lbl.setText(
            f"Invoice: {data.get('invoice_number') or data.get('order_id')}   ·   "
            f"Customer: {data.get('customer_phone') or 'Walk-in'}   ·   "
            f"Date: {str(data.get('created_at') or '')[:10]}"
        )
        self.item_cb.clear()
        for it in items:
            rem = max(0, int(it.get("quantity_purchased") or 0) - int(it.get("quantity_already_processed") or 0))
            tag = "OK" if (it.get("is_eligible") and rem > 0) else "Unavailable"
            self.item_cb.addItem(
                f"{it.get('product_name')}  (Paid {fmt_inr(it.get('price_paid_per_unit') or 0)} · {rem} returnable · {tag})",
                it,
            )
        self._on_item_changed()

    def _on_item_changed(self):
        it = self.item_cb.currentData()
        if not isinstance(it, dict):
            self.proc_btn.setEnabled(False)
            return
        rem = max(0, int(it.get("quantity_purchased") or 0) - int(it.get("quantity_already_processed") or 0))
        eligible = bool(it.get("is_eligible")) and rem > 0
        self.qty_in.setMaximum(max(1, rem))
        self.qty_in.setValue(1)
        self.proc_btn.setEnabled(eligible or bool(self._return_cart))
        self.add_cart_btn.setEnabled(eligible)
        self._update_refund_est()

    def _update_refund_est(self):
        it = self.item_cb.currentData()
        if not isinstance(it, dict):
            self.refund_lbl.setText("₹0.00")
            return
        val = float(it.get("price_paid_per_unit") or 0) * int(self.qty_in.value())
        self.refund_lbl.setText(fmt_inr(val))

    def _process(self):
        if not self._order_data or self._submitting:
            return
        queue = list(self._return_cart)
        if not queue:
            it = self.item_cb.currentData()
            if not isinstance(it, dict):
                return
            qty = int(self.qty_in.value())
            queue = [{
                "item_id": it.get("id"),
                "product_name": it.get("product_name") or "Item",
                "quantity": qty,
                "action": self.action_cb.currentData(),
                "condition": self.cond_cb.currentData(),
                "refund_mode": self.refund_mode_cb.currentData(),
                "reason": self.reason_in.text().strip() or "Customer return",
                "refund_amount": round(float(it.get("price_paid_per_unit") or 0) * qty, 2),
            }]
        inv_ref = self._order_data.get("invoice_number") or self._order_data.get("order_id")
        self._submitting = True
        self.proc_btn.setEnabled(False)

        def _do_all():
            done_items = []
            for entry in queue:
                api.post(
                    "/orders/customer_returns/process/",
                    json_body={
                        "order_id": inv_ref,
                        "item_id": entry["item_id"],
                        "action": entry["action"],
                        "condition": entry["condition"],
                        "refund_mode": entry["refund_mode"],
                        "quantity": entry["quantity"],
                        "reason": entry["reason"],
                    },
                )
                done_items.append(entry)
            return done_items

        def _ok(done_items):
            self._submitting = False
            tot_r = sum(float(x.get("refund_amount") or 0) for x in done_items)
            if confirm(
                self,
                "Return Processed",
                f"Processed {len(done_items)} return/exchange line(s) (Est. {fmt_inr(tot_r)}).\n\nPrint Return Receipt / Provisional Credit Note now?",
            ):
                from ..document_printer import open_return_receipt_dialog
                open_return_receipt_dialog(
                    {
                        "id": inv_ref,
                        "invoice_number": inv_ref,
                        "customer_name": self._order_data.get("customer_name") or self._order_data.get("customer_phone") or "Walk-in Customer",
                        "refund_mode": done_items[0].get("refund_mode") or "ORIGINAL",
                        "reason": done_items[0].get("reason") or "Customer return",
                        "items": done_items,
                        "total_refund": tot_r,
                    },
                    store=load_config().get("active_store"),
                    parent=self,
                )
            self.accept()

        def _err(m):
            self._submitting = False
            self.proc_btn.setEnabled(True)
            show_error(self, "Return Failed", m)

        run_async(_do_all, on_success=_ok, on_error=_err)


class BillInspectorDialog(FreeDialog):
    """Complete Bill Inspector showing items, discounts, payments, GST & quick actions."""

    def __init__(self, parent, order: dict):
        super().__init__(parent)
        self.order = order
        inv = order.get("invoice_number") or order.get("order_id") or f"#{order.get('id')}"
        self.setWindowTitle(f"Bill Inspector — {inv}")
        self.resize(680, 500)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)

        meta = QLabel(
            f"Invoice: {inv}   ·   Status: {str(order.get('status') or '—').upper()}   ·   "
            f"Date: {_fmt_ist(order.get('created_at') or '')}\n"
            f"Customer: {order.get('customer_name') or 'Walk-in'} ({order.get('customer_phone') or '—'})   ·   "
            f"Cashier: {order.get('cashier_name') or '—'}   ·   Payment: {order.get('payment_method') or '—'}\n"
            f"Subtotal: {fmt_inr(order.get('subtotal') or order.get('total_amount') or 0)}   ·   "
            f"Discount: {fmt_inr(order.get('discount_amount') or 0)}   ·   "
            f"Net Payable: {fmt_inr(order.get('total_amount') or 0)}"
        )
        meta.setWordWrap(True)
        meta.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        meta.setStyleSheet("font-size: 12px; color: #E2E8F0; background: #131E31; border: 1px solid #24344F; border-radius: 8px; padding: 10px;")
        lay.addWidget(meta)

        tbl = make_table(["Item", "Qty", "Rate", "GST %", "Line Total"], stretch_cols=[0], row_height=30)
        items = order.get("items") or []
        tbl.setRowCount(len(items))
        for i, it in enumerate(items):
            qty = float(it.get("quantity") or 0)
            rate = float(it.get("price") or it.get("unit_price") or 0)
            set_cell(tbl, i, 0, it.get("product_name") or it.get("name") or "—", bold=True)
            set_cell(tbl, i, 1, f"{qty:g}", align_right=True)
            set_cell(tbl, i, 2, fmt_inr(rate), align_right=True)
            set_cell(tbl, i, 3, f"{float(it.get('gst_rate') or 0):g}%", align_right=True)
            set_cell(tbl, i, 4, fmt_inr(it.get("line_total") or (qty * rate)), align_right=True, bold=True)
        lay.addWidget(tbl, 1)

        br = QHBoxLayout()
        br.addWidget(make_btn("Reprint Thermal", "", lambda: ReceiptDialog(self, order, is_reprint=True).exec()))
        br.addWidget(make_btn("Print A4 Invoice", "", lambda: __import__("app.document_printer", fromlist=["open_invoice_document_dialog"]).open_invoice_document_dialog(order, parent=self)))
        br.addStretch()
        br.addWidget(make_btn("Close", "PrimaryBtn", self.accept))
        lay.addLayout(br)


class SalesHistoryModule(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.orders: list[dict] = []
        self._visible_orders: list[dict] = []
        self._page: int = 1
        self._total_pages: int = 1
        self._total_count: int = 0

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 14, 20, 14)
        root.setSpacing(10)

        hdr, actions = make_page_header(
            "Bills, Returns & Exchanges",
            "Immutable POS invoice ledger, discounts, thermal reprint, office invoices & return inspection",
        )
        actions.addWidget(make_btn("Return / Exchange", "PrimaryBtn", self._open_return_wizard, icon_name="refresh"))
        actions.addWidget(make_btn("Inspect Bill", "", self._inspect_selected_bill))
        actions.addWidget(make_btn("Void Bill", "DangerBtn", self._void_selected_bill))
        actions.addWidget(make_btn("Print Invoice", "", self._open_a4_gst, icon_name="receipt"))
        actions.addWidget(make_btn("View / Reprint", "", self._view_selected, icon_name="printer"))
        actions.addWidget(make_btn("WhatsApp E-Bill", "", self._whatsapp_selected))
        actions.addWidget(make_btn("Copy E-Bill Link", "", self._copy_ebill_link))
        actions.addWidget(make_btn("Export CSV…", "", self._export_csv))
        actions.addWidget(make_btn("Refresh", "", self.on_show, icon_name="refresh"))
        root.addLayout(hdr)

        # KPI Summary Strip
        kr = QHBoxLayout()
        kr.setSpacing(10)
        c1, self.k_bills, _ = make_kpi_card("Matching Bills", "—", icon_name="receipt", icon_bg="#EFF6FF", icon_fg="#172B4D")
        c2, self.k_sales, _ = make_kpi_card("Page Sales Total", "—", value_color="#15803D", icon_name="cash", icon_bg="#ECFDF5", icon_fg="#16A34A")
        c3, self.k_disc, _ = make_kpi_card("Page Discounts", "—", value_color="#D97706", icon_name="tag", icon_bg="#FFFBEB", icon_fg="#D97706")
        c4, self.k_due, _ = make_kpi_card("Credit Due Bills", "—", value_color="#DC2626", icon_name="wallet", icon_bg="#FEF2F2", icon_fg="#DC2626")
        for c in (c1, c2, c3, c4):
            kr.addWidget(c, 1)
        root.addLayout(kr)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        # Tab 1: Invoices
        t1 = QWidget()
        l1 = QVBoxLayout(t1)
        l1.setContentsMargins(12, 12, 12, 10)
        l1.setSpacing(8)

        flt = QHBoxLayout()
        flt.setSpacing(8)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(240)
        self._search_timer.timeout.connect(lambda: self._go_page(1))
        self.search_in = QLineEdit()
        self.search_in.setPlaceholderText("Scan bill QR or search order ID (RS01-POS-…), invoice, customer, or phone…")
        self.search_in.returnPressed.connect(lambda: self._go_page(1))
        self.search_in.textChanged.connect(lambda _: self._search_timer.start())
        flt.addWidget(self.search_in, 2)

        self.date_cb = QComboBox()
        self.date_cb.addItem("All Time", "")
        self.date_cb.addItem("Today", "today")
        self.date_cb.addItem("Last 7 Days", "week")
        self.date_cb.addItem("Last 30 Days", "month")
        self.date_cb.currentIndexChanged.connect(lambda _: self._go_page(1))
        flt.addWidget(self.date_cb)

        self.pay_cb = QComboBox()
        self.pay_cb.addItem("All Payments", "")
        self.pay_cb.addItem("CASH", "CASH")
        self.pay_cb.addItem("UPI", "UPI")
        self.pay_cb.addItem("CARD", "CARD")
        self.pay_cb.addItem("Credit Due / Pay Later", "PAY_LATER")
        self.pay_cb.addItem("Split Payment", "MIXED")
        self.pay_cb.currentIndexChanged.connect(lambda _: self._go_page(1))
        flt.addWidget(self.pay_cb)

        self.status_cb = QComboBox()
        self.status_cb.addItem("All Statuses", "")
        self.status_cb.addItem("Completed / Delivered", "COMPLETED")
        self.status_cb.addItem("Voided / Cancelled", "CANCELLED")
        self.status_cb.addItem("Pending", "PENDING")
        self.status_cb.currentIndexChanged.connect(lambda _: self._go_page(1))
        flt.addWidget(self.status_cb)

        flt.addWidget(make_btn("Find", "PrimaryBtn", lambda: self._go_page(1)))
        l1.addLayout(flt)

        self.orders_tbl = make_table(
            ["Order / Invoice ID", "Customer", "Phone", "Payment", "Amount", "Discount", "Cashier", "Status", "Date & Time"],
            stretch_cols=[0, 1],
            row_height=36,
        )
        self.orders_tbl.doubleClicked.connect(lambda _: self._view_selected())
        l1.addWidget(self.orders_tbl, 1)

        # Pagination bar
        pbar = QHBoxLayout()
        self.page_info_lbl = QLabel("Showing 0 entries")
        self.page_info_lbl.setStyleSheet("font-size: 12px; color: #64748B;")
        pbar.addWidget(self.page_info_lbl)
        pbar.addStretch()
        pbar.addWidget(QLabel("Rows:"))
        self.size_cb = QComboBox()
        for n in ("25", "50", "100"):
            self.size_cb.addItem(n, int(n))
        self.size_cb.currentIndexChanged.connect(lambda _: self._go_page(1))
        pbar.addWidget(self.size_cb)
        self.prev_btn = make_btn("‹ Prev", "", lambda: self._go_page(self._page - 1))
        self.page_num_lbl = QLabel("Page 1 of 1")
        self.page_num_lbl.setStyleSheet("font-size: 12px; font-weight: 700; padding: 0 8px;")
        self.next_btn = make_btn("Next ›", "", lambda: self._go_page(self._page + 1))
        pbar.addWidget(self.prev_btn)
        pbar.addWidget(self.page_num_lbl)
        pbar.addWidget(self.next_btn)
        l1.addLayout(pbar)
        self.tabs.addTab(t1, "Sales Invoices")

        # Tab 2: Returns
        t2 = QWidget()
        l2 = QVBoxLayout(t2)
        l2.setContentsMargins(12, 12, 12, 12)
        self.ret_tbl = make_table(
            ["Return ID", "Date", "Order", "Type", "Condition", "Reason", "Status", "Amount"],
            stretch_cols=[5],
        )
        l2.addWidget(self.ret_tbl, 1)
        self.tabs.addTab(t2, "Returns && Exchanges")

    def on_show(self):
        self._load_orders()
        sid = load_config().get("active_store_id")
        rparams = {"page_size": 100}
        if sid:
            rparams["store"] = sid
        run_async(
            api.get,
            on_success=self._on_returns,
            on_error=lambda _: None,
            path="/admin/returns/",
            params=rparams,
        )

    def _go_page(self, page: int):
        self._page = max(1, min(max(1, self._total_pages), page))
        self._load_orders()

    def _build_filter_params(self, page: int, page_size: int) -> dict:
        sid = load_config().get("active_store_id")
        params: dict = {"page": page, "page_size": page_size}
        if sid:
            params["store"] = sid
        q = _strip_bill_qr(self.search_in.text())
        if q:
            params["search"] = q
        df = self.date_cb.currentData()
        if df:
            params["filter"] = df
        pm = self.pay_cb.currentData()
        if pm:
            params["payment_method"] = pm
        st = self.status_cb.currentData()
        if st:
            params["status"] = st
        return params

    def _load_orders(self):
        params = self._build_filter_params(self._page, int(self.size_cb.currentData() or 25))
        run_async(
            api.get,
            on_success=self._on_orders,
            on_error=lambda m: show_error(self, "Orders Error", m),
            path="/admin/orders/",
            params=params,
        )

    def _on_orders(self, data):
        if isinstance(data, dict) and "results" in data:
            self.orders = list(data.get("results") or [])
            self._total_count = int(data.get("count") or len(self.orders))
            self._total_pages = max(1, int(data.get("total_pages") or 1))
            self._page = int(data.get("current_page") or self._page)
        else:
            self.orders = unwrap_list(data)
            self._total_count = len(self.orders)
            self._total_pages = 1
            self._page = 1
        self._render_orders()

    def _render_orders(self):
        dark = (load_config().get("theme") or "dark").lower() == "dark"
        green = "#4ADE80" if dark else "#15803D"
        amber = "#FBBF24" if dark else "#B45309"
        red = "#F87171" if dark else "#DC2626"

        rows = list(self.orders)
        self._visible_orders = rows
        sum_sales = 0.0
        sum_disc = 0.0
        due_cnt = 0
        self.orders_tbl.setUpdatesEnabled(False)
        try:
            self.orders_tbl.setRowCount(len(rows))
            for i, o in enumerate(rows):
                inv_lbl = o.get("order_id") or o.get("invoice_number") or f"#{o.get('id')}"
                if not str(inv_lbl).startswith("#"):
                    inv_lbl = f"#{inv_lbl}"
                cname = o.get("customer_name") or o.get("user_name") or "Walk-in Customer"
                cphone = o.get("customer_phone") or o.get("user_phone") or "—"
                pm = str(o.get("payment_method") or "—").upper()
                pm_lbl = "Pay Later" if pm in ("PAY_LATER", "KHATA", "CREDIT") else ("Split" if pm == "MIXED" else pm)
                if pm_lbl == "Pay Later":
                    due_cnt += 1
                amt = float(o.get("total_amount") or 0)
                disc = float(o.get("discount_amount") or 0)
                st = str(o.get("status") or "—").upper()
                if st != "CANCELLED":
                    sum_sales += amt
                    sum_disc += disc
                gross = amt + disc
                disc_txt = f"−{fmt_inr(disc)} ({(disc / gross * 100):.1f}% OFF)" if disc > 0 and gross > 0 else "—"
                dt = _fmt_ist(o.get("created_at") or "")

                set_cell(self.orders_tbl, i, 0, inv_lbl, bold=True, user_data=o)
                set_cell(self.orders_tbl, i, 1, cname, bold=(cname != "Walk-in Customer"))
                set_cell(self.orders_tbl, i, 2, cphone)
                set_cell(self.orders_tbl, i, 3, pm_lbl, bold=(pm_lbl == "Pay Later"), color=amber if pm_lbl == "Pay Later" else None)
                set_cell(self.orders_tbl, i, 4, fmt_inr(amt), align_right=True, bold=True)
                set_cell(self.orders_tbl, i, 5, disc_txt, align_right=True, bold=(disc > 0), color=amber if disc > 0 else ("#64748B" if not dark else "#475569"))
                set_cell(self.orders_tbl, i, 6, o.get("cashier_name") or "—")
                scol = green if st in ("COMPLETED", "DELIVERED") else (red if st == "CANCELLED" else amber)
                set_cell(self.orders_tbl, i, 7, st, bold=True, color=scol)
                set_cell(self.orders_tbl, i, 8, dt)
        finally:
            self.orders_tbl.setUpdatesEnabled(True)

        self.k_bills.setText(f"{self._total_count:,}")
        self.k_sales.setText(fmt_inr(sum_sales))
        self.k_disc.setText(fmt_inr(sum_disc))
        self.k_due.setText(str(due_cnt))

        ps = int(self.size_cb.currentData() or 25)
        start = ((self._page - 1) * ps + 1) if self._total_count else 0
        end = min(self._total_count, start + len(self.orders) - 1) if self._total_count else 0
        self.page_info_lbl.setText(f"Showing {start} to {end} of {self._total_count:,} entries")
        self.page_num_lbl.setText(f"Page {self._page} of {self._total_pages}")
        self.prev_btn.setEnabled(self._page > 1)
        self.next_btn.setEnabled(self._page < self._total_pages)

    def _on_returns(self, data):
        rets = unwrap_list(data)
        self.ret_tbl.setUpdatesEnabled(False)
        try:
            self.ret_tbl.setRowCount(len(rets))
            for i, r in enumerate(rets):
                set_cell(self.ret_tbl, i, 0, str(r.get("id") or ""))
                set_cell(self.ret_tbl, i, 1, str(r.get("created_at") or "")[:16].replace("T", " "))
                set_cell(self.ret_tbl, i, 2, str(r.get("order_id") or r.get("order_number") or r.get("order") or "—"))
                set_cell(self.ret_tbl, i, 3, r.get("return_type") or r.get("action") or "RETURN")
                set_cell(self.ret_tbl, i, 4, r.get("condition") or "—")
                set_cell(self.ret_tbl, i, 5, r.get("reason") or "")
                set_cell(self.ret_tbl, i, 6, r.get("status") or "COMPLETED", bold=True)
                set_cell(self.ret_tbl, i, 7, fmt_inr(r.get("refund_amount") or r.get("total_amount") or 0), align_right=True)
        finally:
            self.ret_tbl.setUpdatesEnabled(True)

    def _selected_order(self) -> dict | None:
        row = self.orders_tbl.currentRow()
        if row < 0:
            show_info(self, "Select Invoice", "Select a bill row first.")
            return None
        it = self.orders_tbl.item(row, 0)
        return it.data(Qt.ItemDataRole.UserRole) if it else None

    def _inspect_selected_bill(self):
        order = self._selected_order()
        if not order:
            return
        oid = order.get("id")
        if oid and not order.get("items"):
            run_async(
                api.get,
                on_success=lambda full: BillInspectorDialog(self, full if isinstance(full, dict) else order).exec(),
                on_error=lambda _: BillInspectorDialog(self, order).exec(),
                path=f"/admin/orders/{oid}/",
            )
        else:
            BillInspectorDialog(self, order).exec()

    def _void_selected_bill(self):
        order = self._selected_order()
        if not order:
            return
        if str(order.get("status") or "").upper() == "CANCELLED":
            show_info(self, "Already Voided", "This bill is already cancelled/voided.")
            return
        inv_lbl = order.get("invoice_number") or order.get("order_id") or f"#{order.get('id')}"
        if not confirm(
            self,
            "Void / Cancel Bill",
            f"Void invoice {inv_lbl} ({fmt_inr(order.get('total_amount') or 0)})?\n\n"
            "This will atomically restock unreturned items, reverse Pay Later debt, "
            "loyalty/gift allocations, and adjust the open cash shift.",
        ):
            return
        pin = request_manager_pin(self, f"Void / cancel invoice {inv_lbl}")
        if not pin:
            return
        run_async(
            api.patch,
            on_success=lambda _: (show_info(self, "Bill Voided", f"Invoice {inv_lbl} has been voided and reversed."), self.on_show()),
            on_error=lambda m: show_error(self, "Void Failed", m),
            path=f"/admin/orders/{order.get('id')}/",
            json_body={"status": "CANCELLED", "manager_pin": pin},
        )

    def _get_ebill_url(self, order: dict) -> str:
        url = str(order.get("digital_receipt_url") or order.get("ebill_url") or "").strip()
        if url:
            return url
        inv = str(order.get("invoice_number") or order.get("order_id") or order.get("id") or "").strip()
        base = (load_config().get("api_base_url") or "https://exidash.feroxtimes.com").rstrip("/")
        if base.endswith("/api"):
            base = base[:-4]
        return f"{base}/bill/{inv}/"

    def _copy_ebill_link(self):
        order = self._selected_order()
        if not order:
            return
        url = self._get_ebill_url(order)
        QApplication.clipboard().setText(url)
        show_info(self, "E-Bill Link Copied", f"Digital receipt link copied:\n{url}")

    def _whatsapp_selected(self):
        order = self._selected_order()
        if not order:
            return
        phone = "".join(c for c in str(order.get("customer_phone") or order.get("user_phone") or "") if c.isdigit())
        if len(phone) == 10:
            phone = "91" + phone
        inv = order.get("invoice_number") or order.get("order_id") or f"#{order.get('id')}"
        url = self._get_ebill_url(order)
        text = f"Thank you for shopping with us! Your digital bill #{inv} ({fmt_inr(order.get('total_amount') or 0)}): {url}"
        wa = f"https://wa.me/{phone}?text={urllib.parse.quote(text)}" if phone else f"https://wa.me/?text={urllib.parse.quote(text)}"
        webbrowser.open(wa)

    def _export_csv(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export Matching Bills CSV", "finovapos_sales_bills.csv", "CSV Files (*.csv)")
        if not path:
            return
        params = self._build_filter_params(1, 5000)

        def _write_rows(data):
            rows = data.get("results") if isinstance(data, dict) and "results" in data else unwrap_list(data)
            try:
                with open(path, "w", newline="", encoding="utf-8-sig") as fh:
                    w = csv.writer(fh)
                    w.writerow(["Order ID", "Invoice #", "Customer", "Phone", "Payment", "Amount", "Discount", "Cashier", "Status", "Date & Time"])
                    for o in rows:
                        w.writerow([
                            _safe_csv_cell(o.get("order_id") or ""),
                            _safe_csv_cell(o.get("invoice_number") or ""),
                            _safe_csv_cell(o.get("customer_name") or "Walk-in Customer"),
                            _safe_csv_cell(o.get("customer_phone") or ""),
                            _safe_csv_cell(o.get("payment_method") or ""),
                            o.get("total_amount") or 0,
                            o.get("discount_amount") or 0,
                            _safe_csv_cell(o.get("cashier_name") or ""),
                            _safe_csv_cell(o.get("status") or ""),
                            _safe_csv_cell(_fmt_ist(o.get("created_at") or "")),
                        ])
                show_info(self, "Exported", f"Exported {len(rows):,} matching bill(s) to:\n{path}")
            except Exception as exc:
                show_error(self, "Export Error", str(exc))

        run_async(
            api.get,
            on_success=_write_rows,
            on_error=lambda m: show_error(self, "Export Failed", m),
            path="/admin/orders/",
            params=params,
        )

    def _open_return_wizard(self):
        prefill = ""
        row = self.orders_tbl.currentRow()
        if row >= 0:
            order = self.orders_tbl.item(row, 0).data(Qt.ItemDataRole.UserRole) or {}
            prefill = str(order.get("invoice_number") or order.get("order_id") or "")
        if ReturnExchangeDialog(self, prefill_invoice=prefill).exec():
            self.on_show()

    def _open_a4_gst(self):
        from ..document_printer import open_invoice_document_dialog
        order = self._selected_order()
        if not order:
            return
        oid = order.get("id")
        if oid and not order.get("items"):
            run_async(
                api.get,
                on_success=lambda full: open_invoice_document_dialog(full if isinstance(full, dict) else order, parent=self),
                on_error=lambda _: open_invoice_document_dialog(order, parent=self),
                path=f"/admin/orders/{oid}/",
            )
        else:
            open_invoice_document_dialog(order, parent=self)

    def _view_selected(self):
        order = self._selected_order()
        if not order:
            return
        oid = order.get("id")
        store_meta = load_config().get("active_store") or {}

        def _show_receipt(full):
            payload = dict(full if isinstance(full, dict) else order)
            if store_meta and not payload.get("store_details"):
                payload["store_details"] = store_meta
            ReceiptDialog(self, payload, is_reprint=True).exec()

        if oid and not order.get("items"):
            run_async(
                api.get,
                on_success=_show_receipt,
                on_error=lambda _: _show_receipt(order),
                path=f"/admin/orders/{oid}/",
            )
        else:
            _show_receipt(order)
