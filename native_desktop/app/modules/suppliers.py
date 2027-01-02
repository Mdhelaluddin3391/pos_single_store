"""Industry-standard Suppliers, Purchase Orders (with QR Code + Scan-to-Verify GRN) & Vendor Payables."""
import io
import re
import qrcode
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDoubleSpinBox,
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
from ..feature_flags import resolve_features, subscribe_settings_change, unsubscribe_settings_change
from ..widgets.common import (
    FreeDialog,
    make_btn,
    make_kpi_card,
    make_menu_btn,
    make_page_header,
    make_table,
    make_table_search,
    set_cell,
    show_error,
    show_info,
    unwrap_list,
)
from ..workers import run_async


class VendorDialog(FreeDialog):
    def __init__(self, parent, vendor: dict | None = None, default_consignment: bool = False):
        super().__init__(parent)
        self.vendor = vendor
        is_edit = bool(vendor)
        self.setWindowTitle(
            ("Edit Partner / Supplier" if is_edit else ("Add Consignment Partner" if default_consignment else "Add Supplier"))
        )
        self.setFixedWidth(480)
        d = vendor or {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 20, 20, 20)
        form = QFormLayout()
        self.name_in = QLineEdit(str(d.get("name") or ""))
        self.type_cb = QComboBox()
        feats = resolve_features()
        vtypes = [
            ("WHOLESALER_STOCKIST", "Wholesaler / Stockist"),
            ("COMPANY_DISTRIBUTOR", "Company Distributor"),
            ("LOCAL_PRODUCE", "Local Produce / Direct"),
        ]
        if feats.get("consignment_partners", False) or default_consignment or d.get("vendor_type") == "CONSIGNMENT_PARTNER":
            vtypes.insert(0, ("CONSIGNMENT_PARTNER", "Consignment Partner (Commission Sales)"))
        for code, lbl in vtypes:
            self.type_cb.addItem(lbl, code)
        raw_t = str(d.get("vendor_type") or ("CONSIGNMENT_PARTNER" if default_consignment else "WHOLESALER_STOCKIST"))
        target_type = "COMPANY_DISTRIBUTOR" if raw_t == "DISTRIBUTOR" else raw_t
        idx_t = self.type_cb.findData(target_type)
        if idx_t >= 0:
            self.type_cb.setCurrentIndex(idx_t)

        self.comm_spin = QDoubleSpinBox()
        self.comm_spin.setRange(0.0, 90.0)
        self.comm_spin.setDecimals(2)
        self.comm_spin.setSuffix(" %")
        self.comm_spin.setValue(float(d.get("default_commission_percentage") or 10.0))

        self.contact_in = QLineEdit(str(d.get("contact_person") or ""))
        self.phone_in = QLineEdit(str(d.get("phone") or ""))
        self.email_in = QLineEdit(str(d.get("email") or ""))
        self.gst_in = QLineEdit(str(d.get("gstin") or ""))
        self.gst_in.setPlaceholderText("15-char GSTIN (optional)")
        self.addr_in = QLineEdit(str(d.get("address") or ""))
        self.city_in = QLineEdit(str(d.get("city") or ""))
        self.credit_days = QSpinBox()
        self.credit_days.setRange(0, 365)
        self.credit_days.setSuffix(" days")
        self.credit_days.setValue(int(d.get("credit_period_days") or 0))
        self.upi_in = QLineEdit(str(d.get("upi_id") or ""))
        self.upi_in.setPlaceholderText("partner@upi (for fast payouts)")
        self.bank_name_in = QLineEdit(str(d.get("bank_name") or ""))
        self.bank_in = QLineEdit(str(d.get("bank_account_number") or ""))
        self.ifsc_in = QLineEdit(str(d.get("bank_ifsc") or ""))

        form.addRow("Name *:", self.name_in)
        form.addRow("Vendor Type:", self.type_cb)
        self._comm_lbl = QLabel("Store Commission %:")
        form.addRow(self._comm_lbl, self.comm_spin)
        form.addRow("Contact Person:", self.contact_in)
        form.addRow("Phone *:", self.phone_in)
        self._credit_lbl = QLabel("Credit Period:")
        form.addRow(self._credit_lbl, self.credit_days)
        form.addRow("GSTIN:", self.gst_in)
        form.addRow("Address:", self.addr_in)
        form.addRow("City:", self.city_in)
        form.addRow("Email:", self.email_in)
        form.addRow("UPI ID:", self.upi_in)
        form.addRow("Bank Name:", self.bank_name_in)
        form.addRow("Bank Account No.:", self.bank_in)
        form.addRow("Bank IFSC:", self.ifsc_in)
        lay.addLayout(form)

        def _sync_type_fields():
            is_cp = self.type_cb.currentData() == "CONSIGNMENT_PARTNER"
            self._comm_lbl.setVisible(is_cp)
            self.comm_spin.setVisible(is_cp)
            self._credit_lbl.setVisible(not is_cp)
            self.credit_days.setVisible(not is_cp)

        self.type_cb.currentIndexChanged.connect(lambda _: _sync_type_fields())
        _sync_type_fields()

        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(make_btn("Cancel", "", self.reject))
        self.save_btn = make_btn("Save", "PrimaryBtn", self._save)
        row.addWidget(self.save_btn)
        lay.addLayout(row)

    def _save(self):
        name = self.name_in.text().strip()
        phone = self.phone_in.text().strip()
        gstin = self.gst_in.text().strip().upper()
        if not name:
            show_error(self, "Validation", "Name is required.")
            return
        if len(re.sub(r"\D+", "", phone)) < 7:
            show_error(self, "Validation", "Enter a valid supplier phone number (at least 7 digits).")
            return
        if gstin and not re.match(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$", gstin):
            show_error(self, "Invalid GSTIN", "Enter a valid 15-character Indian GSTIN (or leave blank).")
            return
        vtype = str(self.type_cb.currentData() or "WHOLESALER_STOCKIST")
        payload = {
            "name": name,
            "vendor_type": vtype,
            "default_commission_percentage": round(float(self.comm_spin.value()), 2),
            "contact_person": self.contact_in.text().strip(),
            "phone": phone,
            "credit_period_days": 0 if vtype == "CONSIGNMENT_PARTNER" else int(self.credit_days.value()),
            "gstin": gstin,
            "address": self.addr_in.text().strip(),
            "city": self.city_in.text().strip(),
            "email": self.email_in.text().strip(),
            "upi_id": self.upi_in.text().strip(),
            "bank_name": self.bank_name_in.text().strip(),
            "bank_account_number": self.bank_in.text().strip(),
            "bank_ifsc": self.ifsc_in.text().strip().upper(),
        }
        self.save_btn.setEnabled(False)

        def run():
            if self.vendor and self.vendor.get("id"):
                return api.patch(f"/admin/vendors/{self.vendor['id']}/", json_body=payload)
            return api.post("/admin/vendors/", json_body=payload)

        run_async(run, on_success=lambda _: (show_info(self, "Saved", f"'{name}' saved successfully."), self.accept()), on_error=lambda m: (self.save_btn.setEnabled(True), show_error(self, "Save Failed", m)))


class PartnerLedgerDialog(FreeDialog):
    """Date-wise Sold Items & Commission Ledger for a Consignment Partner."""
    def __init__(self, parent, vendor: dict):
        super().__init__(parent)
        self.vendor = vendor
        self.setWindowTitle(f"Partner Sales Ledger — {vendor.get('name') or 'Partner'}")
        self.resize(860, 520)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)

        kr = QHBoxLayout()
        kr.setSpacing(10)
        c1, self.k_gross, _ = make_kpi_card("Total Sold (Gross)", "₹0")
        c2, self.k_comm, _ = make_kpi_card("Store Commission", "₹0", value_color="#4ADE80")
        c3, self.k_pend, _ = make_kpi_card("Pending Payout", "₹0", value_color="#FBBF24")
        c4, self.k_paid, _ = make_kpi_card("Total Paid", "₹0", value_color="#60A5FA")
        for c in (c1, c2, c3, c4):
            kr.addWidget(c, 1)
        lay.addLayout(kr)

        self.tbl = make_table(
            ["Date", "Invoice", "Item", "Qty", "Gross Sale", "Comm %", "Store Comm", "Partner Payout", "Status"],
            stretch_cols=[2],
        )
        lay.addWidget(self.tbl, 1)

        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(make_btn("Close", "", self.accept))
        lay.addLayout(row)

        sid = load_config().get("active_store_id")
        run_async(
            api.get,
            on_success=self._on_loaded,
            on_error=lambda m: show_error(self, "Ledger Error", m),
            path=f"/admin/vendors/{vendor['id']}/sales_history/",
            params={"store_id": sid} if sid else None,
        )

    def _on_loaded(self, data):
        if not isinstance(data, dict):
            return
        s = data.get("summary") or {}
        self.k_gross.setText(fmt_inr(s.get("total_gross_sales") or 0))
        self.k_comm.setText(fmt_inr(s.get("total_commission_earned") if s.get("total_commission_earned") is not None else (s.get("total_commission") or 0)))
        self.k_pend.setText(fmt_inr(s.get("unsettled_payout_amount") or 0))
        self.k_paid.setText(fmt_inr(s.get("settled_payout_amount") or 0))
        items = data.get("items") or []
        self.tbl.setUpdatesEnabled(False)
        try:
            self.tbl.setRowCount(len(items))
            for i, it in enumerate(items):
                settled = bool(it.get("is_vendor_settled"))
                set_cell(self.tbl, i, 0, str(it.get("order_date") or it.get("date") or "")[:16].replace("T", " "))
                set_cell(self.tbl, i, 1, it.get("invoice_number") or it.get("order_id") or "—")
                set_cell(self.tbl, i, 2, it.get("product_name") or "—", bold=True)
                set_cell(self.tbl, i, 3, f"{it.get('quantity', 0)}", align_right=True)
                set_cell(self.tbl, i, 4, fmt_inr(it.get("gross_total") if it.get("gross_total") is not None else (it.get("gross_amount") or 0)), align_right=True)
                set_cell(self.tbl, i, 5, f"{float(it.get('commission_rate') or 0):.1f}%", align_right=True)
                set_cell(self.tbl, i, 6, fmt_inr(it.get("commission_amount") or 0), align_right=True, color="#4ADE80")
                set_cell(self.tbl, i, 7, fmt_inr(it.get("vendor_payout") or 0), align_right=True, bold=True)
                set_cell(
                    self.tbl,
                    i,
                    8,
                    it.get("settlement_number") or "Settled" if settled else "Pending",
                    color="#4ADE80" if settled else "#FBBF24",
                    bold=True,
                )
        finally:
            self.tbl.setUpdatesEnabled(True)


class PartnerSettleDialog(FreeDialog):
    """Preview unsettled commission sales and finalize payout to a Consignment Partner."""
    def __init__(self, parent, vendor: dict):
        super().__init__(parent)
        self.vendor = vendor
        self.setWindowTitle(f"Settle Partner Payout — {vendor.get('name') or 'Partner'}")
        self.setFixedWidth(480)
        self._net_payable = 0.0

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(10)

        self.summary_lbl = QLabel("Loading unsettled sales preview…")
        self.summary_lbl.setWordWrap(True)
        self.summary_lbl.setStyleSheet(
            "background: #121D30; border: 1px solid #24344F; border-radius: 10px; "
            "padding: 12px; font-size: 12.5px; color: #E2E8F0;"
        )
        lay.addWidget(self.summary_lbl)

        form = QFormLayout()
        form.setSpacing(8)
        self.paid_spin = QDoubleSpinBox()
        self.paid_spin.setRange(0, 99999999)
        self.paid_spin.setDecimals(2)
        self.paid_spin.setPrefix("₹ ")
        self.mode_cb = QComboBox()
        self.mode_cb.addItems(["UPI", "CASH", "BANK_TRANSFER", "CHEQUE"])
        self.ref_in = QLineEdit()
        self.ref_in.setPlaceholderText("UTR / Bank Ref / Voucher # (optional)")
        self.notes_in = QLineEdit()
        self.notes_in.setPlaceholderText("Optional payout notes")
        form.addRow("Payout Amount:", self.paid_spin)
        form.addRow("Payment Mode:", self.mode_cb)
        form.addRow("Transaction Ref:", self.ref_in)
        form.addRow("Notes:", self.notes_in)
        lay.addLayout(form)

        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(make_btn("Cancel", "", self.reject))
        self.pay_btn = make_btn("Confirm && Settle Payout", "SuccessBtn", self._submit, icon_name="cash")
        self.pay_btn.setEnabled(False)
        row.addWidget(self.pay_btn)
        lay.addLayout(row)

        sid = load_config().get("active_store_id")
        run_async(
            api.get,
            on_success=self._on_preview,
            on_error=lambda m: self.summary_lbl.setText(f"Could not load preview: {m}"),
            path=f"/admin/vendors/{vendor['id']}/settlement_preview/",
            params={"store_id": sid} if sid else None,
        )

    def _on_preview(self, data):
        if not isinstance(data, dict):
            return
        cnt = int(data.get("unsettled_items_count") or len(data.get("items") or []))
        gross = float(data.get("total_sales_amount") if data.get("total_sales_amount") is not None else (data.get("total_gross_sales") or data.get("total_sales") or 0))
        comm = float(data.get("commission_amount") if data.get("commission_amount") is not None else (data.get("total_commission") or 0))
        net = float(data.get("net_payable") or 0)
        self._net_payable = net
        upi = self.vendor.get("upi_id") or "Not set"
        if cnt <= 0 or net <= 0:
            self.summary_lbl.setText(
                f"No unsettled sales pending for {self.vendor.get('name')}.\nAll delivered items have already been settled."
            )
            self.pay_btn.setEnabled(False)
            return
        self.summary_lbl.setText(
            f"Partner: {self.vendor.get('name')}  (UPI: {upi})\n"
            f"Unsettled Items: {cnt}\n"
            f"Gross Sales: {fmt_inr(gross)}   |   Your Commission: {fmt_inr(comm)}\n"
            f"Net Payable to Partner: {fmt_inr(net)}"
        )
        self.paid_spin.setValue(net)
        self.pay_btn.setEnabled(True)

    def _submit(self):
        cfg = load_config()
        payload = {
            "payment_method": self.mode_cb.currentText(),
            "paid_amount": round(float(self.paid_spin.value()), 2),
            "transaction_reference": self.ref_in.text().strip(),
            "notes": self.notes_in.text().strip(),
            "counter_name": cfg.get("terminal_name") or "Counter 1",
        }
        self.pay_btn.setEnabled(False)
        run_async(
            api.post,
            on_success=lambda r: (
                show_info(
                    self,
                    "Partner Settled",
                    f"{r.get('message') or 'Settlement recorded.'}\n"
                    f"Settlement Ref: {r.get('settlement_number') or '—'}\n"
                    f"Store Commission Realized: {fmt_inr(r.get('commission_amount') or 0)}",
                ),
                self.accept(),
            ),
            on_error=lambda m: (self.pay_btn.setEnabled(True), show_error(self, "Settlement Failed", m)),
            path=f"/admin/vendors/{self.vendor['id']}/settle/",
            json_body=payload,
        )


class CommissionSlabsDialog(FreeDialog):
    """Manage default category-wise commission percentages for Consignment Partners."""
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Category Commission Slabs")
        self.resize(560, 400)
        self._categories: list[dict] = []

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)

        top = QHBoxLayout()
        self.cat_cb = QComboBox()
        self.pct_spin = QDoubleSpinBox()
        self.pct_spin.setRange(0.0, 90.0)
        self.pct_spin.setDecimals(2)
        self.pct_spin.setValue(10.0)
        self.pct_spin.setSuffix(" %")
        top.addWidget(self.cat_cb, 1)
        top.addWidget(self.pct_spin)
        top.addWidget(make_btn("+ Save Slab", "PrimaryBtn", self._add_slab))
        lay.addLayout(top)

        self.tbl = make_table(["Category", "Commission %", "Active"], stretch_cols=[0])
        lay.addWidget(self.tbl, 1)

        foot = QHBoxLayout()
        foot.addWidget(make_btn("Delete Selected", "DangerBtn", self._del_slab))
        foot.addStretch()
        foot.addWidget(make_btn("Close", "", self.accept))
        lay.addLayout(foot)

        self._load()

    def _load(self):
        run_async(api.get, on_success=self._on_cats, on_error=lambda _: None, path="/admin/categories/", params={"paginate": "false"})
        run_async(api.get, on_success=self._on_slabs, on_error=lambda _: None, path="/admin/commission-slabs/")

    def _on_cats(self, data):
        self._categories = unwrap_list(data)
        self.cat_cb.clear()
        for c in self._categories:
            self.cat_cb.addItem(str(c.get("name") or f"Cat #{c.get('id')}"), c.get("id"))

    def _on_slabs(self, data):
        rows = unwrap_list(data)
        self.tbl.setRowCount(len(rows))
        for i, r in enumerate(rows):
            set_cell(self.tbl, i, 0, r.get("category_name") or str(r.get("category") or "—"), bold=True, user_data=r)
            set_cell(self.tbl, i, 1, f"{float(r.get('default_commission_percentage') or 0):.2f}%", align_right=True, bold=True, color="#4ADE80")
            set_cell(self.tbl, i, 2, "Active" if r.get("is_active", True) else "Inactive")

    def _add_slab(self):
        cid = self.cat_cb.currentData()
        if not cid:
            return
        run_async(
            api.post,
            on_success=lambda _: self._load(),
            on_error=lambda m: show_error(self, "Slab Error", m),
            path="/admin/commission-slabs/",
            json_body={"category": cid, "default_commission_percentage": round(float(self.pct_spin.value()), 2), "is_active": True},
        )

    def _del_slab(self):
        row = self.tbl.currentRow()
        if row < 0:
            return
        slab = self.tbl.item(row, 0).data(Qt.ItemDataRole.UserRole)
        if slab and slab.get("id"):
            run_async(api.delete, on_success=lambda _: self._load(), on_error=lambda m: show_error(self, "Delete Error", m), path=f"/admin/commission-slabs/{slab['id']}/")


class CreatePoDialog(FreeDialog):
    """Create a real Purchase Order with vendor + line items."""
    def __init__(self, parent, vendors: list[dict], products: list[dict]):
        super().__init__(parent)
        self.setWindowTitle("Create Purchase Order (PO)")
        self.resize(620, 480)
        self.lines: list[dict] = []

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(10)

        top = QFormLayout()
        self.vendor_cb = QComboBox()
        for v in vendors:
            self.vendor_cb.addItem(f"{v.get('name')}  ({v.get('credit_period_days') or 0}d credit)", v.get("id"))
        self.exp_date = QLineEdit()
        self.exp_date.setPlaceholderText("YYYY-MM-DD (optional)")
        self.notes_in = QLineEdit()
        self.notes_in.setPlaceholderText("Delivery instructions / terms")
        top.addRow("Supplier *:", self.vendor_cb)
        top.addRow("Expected Delivery:", self.exp_date)
        top.addRow("Notes:", self.notes_in)
        lay.addLayout(top)

        add_row = QHBoxLayout()
        self.prod_cb = QComboBox()
        for p in products:
            pid = p.get("product_id") or p.get("id")
            self.prod_cb.addItem(f"{p.get('name')}  [{p.get('barcode') or p.get('sku') or ''}]", (pid, p.get("name"), float(p.get("purchase_cost") or p.get("cost_price") or 0)))
        self.qty_in = QDoubleSpinBox(); self.qty_in.setRange(1, 99999); self.qty_in.setValue(10); self.qty_in.setPrefix("Qty ")
        self.cost_in = QDoubleSpinBox(); self.cost_in.setRange(0, 999999); self.cost_in.setDecimals(2); self.cost_in.setPrefix("₹")
        add_row.addWidget(self.prod_cb, 2)
        add_row.addWidget(self.qty_in)
        add_row.addWidget(self.cost_in)
        add_row.addWidget(make_btn("+ Add", "PrimaryBtn", self._add_line))
        lay.addLayout(add_row)

        self.tbl = make_table(["Product", "Qty Ordered", "Est. Unit Cost", "Est. Total"], stretch_cols=[0])
        lay.addWidget(self.tbl, 1)

        if not products:
            warn = QLabel("Note: Purchase Orders link to your Products Master catalog. Add a product in Products if the list is empty.")
            warn.setWordWrap(True); warn.setStyleSheet("color: #D97706; font-size: 11.5px;")
            lay.addWidget(warn)

        row = QHBoxLayout()
        self.tot_lbl = QLabel("Est. Total: ₹0.00")
        self.tot_lbl.setStyleSheet("font-weight: 700; font-size: 13px;")
        row.addWidget(self.tot_lbl)
        row.addStretch()
        row.addWidget(make_btn("Cancel", "", self.reject))
        row.addWidget(make_btn("Create PO", "SuccessBtn", self._submit))
        lay.addLayout(row)

    def _add_line(self):
        data = self.prod_cb.currentData()
        if not data:
            return
        pid, name, default_cost = data
        cost = float(self.cost_in.value()) or default_cost
        qty = float(self.qty_in.value())
        self.lines.append({"product_id": pid, "name": name, "quantity_ordered": qty, "estimated_unit_cost": cost})
        self._render()

    def _render(self):
        self.tbl.setRowCount(len(self.lines))
        total = 0.0
        for i, ln in enumerate(self.lines):
            lt = ln["quantity_ordered"] * ln["estimated_unit_cost"]
            total += lt
            set_cell(self.tbl, i, 0, ln["name"], bold=True)
            set_cell(self.tbl, i, 1, f"{ln['quantity_ordered']:g}", align_right=True)
            set_cell(self.tbl, i, 2, fmt_inr(ln["estimated_unit_cost"]), align_right=True)
            set_cell(self.tbl, i, 3, fmt_inr(lt), align_right=True, bold=True)
        self.tot_lbl.setText(f"Est. Total: {fmt_inr(total)}")

    def _submit(self):
        vid = self.vendor_cb.currentData()
        if not vid or not self.lines:
            show_error(self, "Validation", "Select a supplier and add at least one product line item.")
            return
        payload = {
            "vendor_id": vid,
            "store_id": load_config().get("active_store_id"),
            "expected_delivery_date": self.exp_date.text().strip() or None,
            "notes": self.notes_in.text().strip(),
            "items": [
                {"product_id": ln["product_id"], "quantity_ordered": ln["quantity_ordered"], "estimated_unit_cost": ln["estimated_unit_cost"]}
                for ln in self.lines
            ],
        }
        run_async(
            api.post,
            on_success=lambda res: (show_info(self, "PO Created", f"Purchase Order created: {(res or {}).get('po_number') or (res or {}).get('po', {}).get('po_number') or 'OK'}"), self.accept()),
            on_error=lambda m: show_error(self, "Create PO Failed", m),
            path="/inventory/procurement/po/",
            json_body=payload,
        )


class PoQrDialog(FreeDialog):
    """Displays a crisp scannable QR code for a Purchase Order to send to the supplier."""
    def __init__(self, parent, po: dict):
        super().__init__(parent)
        po_num = po.get("po_number") or f"PO-{po.get('id')}"
        vendor = po.get("vendor_name") or str(po.get("vendor") or "")
        self.setWindowTitle(f"PO QR Code — {po_num}")
        self.setFixedSize(360, 430)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(10)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        title = QLabel(po_num)
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setStyleSheet("font-size: 18px; font-weight: 800;")
        lay.addWidget(title)

        sub = QLabel(f"Supplier: {vendor}\nStatus: {po.get('status') or 'CONFIRMED'}  ·  {fmt_inr(po.get('total_estimated_amount') if po.get('total_estimated_amount') is not None else (po.get('total_amount') or 0))}")
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub.setObjectName("MutedLabel")
        lay.addWidget(sub)

        qr = qrcode.make(str(po_num).strip())
        buf = io.BytesIO()
        qr.save(buf, format="PNG")
        px = QPixmap()
        px.loadFromData(buf.getvalue(), "PNG")
        img_lbl = QLabel()
        img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        img_lbl.setPixmap(px.scaled(240, 240, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        img_lbl.setStyleSheet("background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 12px; padding: 10px;")
        lay.addWidget(img_lbl)

        tip = QLabel("Share this QR with your supplier. Scan it back inside 'Scan / Verify PO' when stock arrives.")
        tip.setWordWrap(True)
        tip.setAlignment(Qt.AlignmentFlag.AlignCenter)
        tip.setObjectName("MutedLabel")
        lay.addWidget(tip)

        lay.addWidget(make_btn("Close", "DarkBtn", self.accept))


class VendorPaymentDialog(FreeDialog):
    """Record partial or full payment against a distributor credit invoice."""
    def __init__(self, parent, inv: dict):
        super().__init__(parent)
        self.inv = inv
        self.setWindowTitle(f"Pay Vendor — {inv.get('invoice_number') or inv.get('distributor_invoice_number')}")
        self.setFixedWidth(420)
        rem = float(inv.get("remaining_amount") or inv.get("balance_due") or inv.get("total_amount") or 0)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 20, 20, 20)
        lay.setSpacing(10)
        lay.addWidget(QLabel(f"Vendor: {inv.get('vendor_name') or '—'}"))
        due_lbl = QLabel(f"Remaining Balance: {fmt_inr(rem)}")
        due_lbl.setStyleSheet("font-size: 14px; font-weight: 700; color: #DC2626;")
        lay.addWidget(due_lbl)

        form = QFormLayout()
        self.amt_in = QDoubleSpinBox(); self.amt_in.setRange(0.01, max(0.01, rem)); self.amt_in.setDecimals(2); self.amt_in.setValue(max(0.01, rem))
        self.mode_cb = QComboBox(); self.mode_cb.addItems(["BANK_TRANSFER", "UPI", "CASH", "CHEQUE"])
        self.ref_in = QLineEdit(); self.ref_in.setPlaceholderText("UTR / cheque / ref no.")
        self.note_in = QLineEdit()
        form.addRow("Amount ₹ *:", self.amt_in)
        form.addRow("Method:", self.mode_cb)
        form.addRow("Reference:", self.ref_in)
        form.addRow("Notes:", self.note_in)
        lay.addLayout(form)

        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(make_btn("Cancel", "", self.reject))
        self.pay_btn = make_btn("Record Payment", "SuccessBtn", self._submit)
        row.addWidget(self.pay_btn)
        lay.addLayout(row)

    def _submit(self):
        cfg = load_config()
        payload = {
            "amount": round(float(self.amt_in.value()), 2),
            "payment_method": self.mode_cb.currentText(),
            "transaction_reference": self.ref_in.text().strip(),
            "notes": self.note_in.text().strip(),
            "counter_name": str(cfg.get("terminal_name") or "Counter 1").strip(),
        }
        self.pay_btn.setEnabled(False)
        run_async(
            api.post,
            on_success=lambda _: (show_info(self, "Payment Recorded", f"Paid {fmt_inr(payload['amount'])} against invoice."), self.accept()),
            on_error=lambda m: (self.pay_btn.setEnabled(True), show_error(self, "Payment Failed", m)),
            path=f"/admin/distributor-invoices/{self.inv['id']}/record_payment/",
            json_body=payload,
        )


class SuppliersModule(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.vendors: list[dict] = []
        self.pos: list[dict] = []
        self.products: list[dict] = []
        self.invoices: list[dict] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(12)

        hdr, actions = make_page_header(
            "Suppliers, Purchase Orders & Payables",
            "Vendor credit days, PO creation with QR code, scan-to-verify receiving & vendor settlements",
        )
        actions.addWidget(make_btn("Add Supplier", "", self._add_vendor, icon_name="plus"))
        actions.addWidget(make_btn("Create PO", "PrimaryBtn", self._create_po, icon_name="plus"))
        actions.addWidget(make_btn("Refresh", "", self.on_show, icon_name="refresh"))
        root.addLayout(hdr)

        kr = QHBoxLayout(); kr.setSpacing(12)
        c1, self.k_vendors, _ = make_kpi_card("Active Suppliers", "0", icon_name="truck", icon_bg="#EFF6FF", icon_fg="#2563EB")
        c2, self.k_pos, _ = make_kpi_card("Purchase Orders", "0", icon_name="receipt", icon_bg="#EEF2FF", icon_fg="#4F46E5")
        c3, self.k_pay, _ = make_kpi_card("Pending Vendor Payable", "₹0", value_color="#DC2626", icon_name="wallet", icon_bg="#FEF2F2", icon_fg="#DC2626")
        for c in (c1, c2, c3):
            kr.addWidget(c, 1)
        root.addLayout(kr)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        # Tab 1: Suppliers
        t1 = QWidget(); l1 = QVBoxLayout(t1); l1.setContentsMargins(14, 14, 14, 14)
        self._v_search_timer = QTimer(self)
        self._v_search_timer.setSingleShot(True)
        self._v_search_timer.setInterval(120)
        self._v_search_timer.timeout.connect(self._render_vendors)
        self.v_search = QLineEdit(); self.v_search.setPlaceholderText("Search suppliers by name, phone, city, or GSTIN…")
        self.v_search.textChanged.connect(lambda _: self._v_search_timer.start())
        v_bar = QHBoxLayout()
        v_bar.addWidget(self.v_search, 1)
        v_bar.addWidget(make_btn("Print Vendor Statement", "", self._print_vendor_statement, icon_name="receipt"))
        l1.addLayout(v_bar)
        self.v_tbl = make_table(["Name", "Type", "Contact", "Phone", "Credit Days", "City", "GSTIN", "Status"], stretch_cols=[0])
        self.v_tbl.doubleClicked.connect(lambda _: self._edit_vendor())
        l1.addWidget(self.v_tbl, 1)
        self.tabs.addTab(t1, "Suppliers")

        # Tab 2: Purchase Orders + QR + Scan Verify (+ Auto-Reorder modal)
        t2 = QWidget(); l2 = QVBoxLayout(t2); l2.setContentsMargins(14, 14, 14, 14); l2.setSpacing(10)
        scan_row = QHBoxLayout()
        self.po_scan_in = QLineEdit()
        self.po_scan_in.setPlaceholderText("Scan or type PO QR code (e.g. PO-202612-001) to verify delivery…")
        self.po_scan_in.returnPressed.connect(self._scan_verify_po)
        scan_row.addWidget(self.po_scan_in, 1)
        scan_row.addWidget(make_btn("Verify PO", "PrimaryBtn", self._scan_verify_po))
        self._auto_reorder_btn = make_btn("Auto-Reorder", "", self._open_auto_reorder_dialog)
        scan_row.addWidget(self._auto_reorder_btn)
        scan_row.addWidget(make_menu_btn("PO Actions ▾", [
            ("Show PO QR Code", self._show_po_qr),
            ("Open / Print PO PDF", self._open_po_pdf),
            ("Send PO on WhatsApp", self._send_po_whatsapp),
            None,
            ("Cancel Selected PO", self._cancel_selected_po),
        ]))
        l2.addLayout(scan_row)
        self.po_tbl = make_table(["PO No.", "Date", "Vendor", "Expected", "Status", "Total Amount"], stretch_cols=[2])
        self.po_tbl.doubleClicked.connect(lambda _: self._show_po_qr())
        l2.addWidget(self.po_tbl, 1)
        self.tabs.addTab(t2, "Purchase Orders && QR")
        self._auto_vendors: list[dict] = []

        # Tab 4: Distributor Invoices & Payables
        t3 = QWidget(); l3 = QVBoxLayout(t3); l3.setContentsMargins(14, 14, 14, 14); l3.setSpacing(10)
        self.ap_aging_lbl = QLabel("AP Aging:  Overdue: ₹0.00 (0)  ·  Due ≤ 7d: ₹0.00 (0)  ·  Total Payable: ₹0.00")
        self.ap_aging_lbl.setStyleSheet(
            "background: #131E31; border: 1px solid #24344F; border-radius: 8px; "
            "padding: 6px 12px; font-size: 11.5px; font-weight: 600; color: #CBD5E1;"
        )
        l3.addWidget(self.ap_aging_lbl)
        self.inv_tbl = make_table(["Bill / Invoice", "Vendor", "Due Date", "Total", "Remaining Due", "Status"], stretch_cols=[1])
        self.inv_tbl.doubleClicked.connect(lambda _: self._pay_vendor_inv())
        pr = QHBoxLayout()
        pr.addWidget(make_table_search(self.inv_tbl, "Search invoice or vendor…"), 1)
        pr.addStretch()
        pr.addWidget(make_btn("Record Vendor Payment", "SuccessBtn", self._pay_vendor_inv, icon_name="cash"))
        l3.addLayout(pr)
        l3.addWidget(self.inv_tbl, 1)
        self.tabs.addTab(t3, "Payables && Invoices")

        # Tab 5: Supplier Returns & Debit Notes
        t_ret = QWidget(); lr = QVBoxLayout(t_ret); lr.setContentsMargins(14, 14, 14, 14); lr.setSpacing(8)
        self.sret_tbl = make_table(["Debit Note #", "Date", "Supplier", "Item", "Qty", "Cost", "Total", "Reason"], stretch_cols=[3])
        rb = QHBoxLayout()
        rb.addWidget(make_table_search(self.sret_tbl, "Search debit note, supplier, or item…"), 1)
        rb.addStretch()
        rb.addWidget(make_btn("Print Debit Note", "", self._print_selected_debit_note, icon_name="receipt"))
        rb.addWidget(make_btn("+ New Debit Note", "DangerBtn", self._create_supplier_return))
        lr.addLayout(rb)
        lr.addWidget(self.sret_tbl, 1)
        self.tabs.addTab(t_ret, "Returns && Debit Notes")
        # Tab 6: Consignment Partners & Commission Payouts (shown only when enabled in Settings → Store Profile)
        t_cp = QWidget(); self._partner_tab = t_cp; lcp = QVBoxLayout(t_cp); lcp.setContentsMargins(14, 14, 14, 14); lcp.setSpacing(10)
        cp_bar = QHBoxLayout()
        cp_note = QLabel("Commission-based partner stock: receive stock at ₹0 upfront cost, auto-cut store commission on POS sale, and settle partner payouts.")
        cp_note.setWordWrap(True)
        cp_note.setObjectName("MutedLabel")
        cp_bar.addWidget(cp_note, 1)
        cp_bar.addWidget(make_btn("+ Add Partner", "PrimaryBtn", self._add_consignment_partner, icon_name="plus"))
        cp_bar.addWidget(make_btn("Category Slabs", "", lambda: CommissionSlabsDialog(self).exec()))
        cp_bar.addWidget(make_btn("Sold Ledger", "", self._open_partner_ledger))
        cp_bar.addWidget(make_btn("Print Payout Advice", "", self._print_partner_settlement, icon_name="receipt"))
        cp_bar.addWidget(make_btn("Settle && Pay", "SuccessBtn", self._settle_partner, icon_name="cash"))
        lcp.addLayout(cp_bar)
        self.cp_tbl = make_table(
            ["Partner Name", "Phone", "Commission %", "UPI ID", "Pending Payout", "Total Paid", "Status"],
            stretch_cols=[0],
        )
        self.cp_tbl.doubleClicked.connect(lambda _: self._open_partner_ledger())
        lcp.addWidget(self.cp_tbl, 1)
        self.tabs.addTab(t_cp, "Partner Payouts && Commission")

        self._apply_feature_flags()
        subscribe_settings_change(self._apply_feature_flags)

    def _apply_feature_flags(self):
        feats = resolve_features()
        if hasattr(self, "_auto_reorder_btn"):
            self._auto_reorder_btn.setVisible(bool(feats.get("auto_reorder", True)))
        p_idx = self.tabs.indexOf(self._partner_tab)
        if p_idx >= 0:
            self.tabs.setTabVisible(p_idx, bool(feats.get("consignment_partners", False)))
        if not self.tabs.isTabVisible(self.tabs.currentIndex()):
            self.tabs.setCurrentIndex(0)

    def on_show(self):
        self._apply_feature_flags()
        sid = load_config().get("active_store_id")
        run_async(api.get, on_success=self._on_vendors, on_error=lambda m: show_error(self, "Suppliers Error", m), path="/admin/vendors/", params={"page_size": 200})
        run_async(api.get, on_success=self._on_pos, on_error=lambda _: None, path="/inventory/procurement/po/")
        run_async(api.get, on_success=lambda d: setattr(self, "products", unwrap_list(d)), on_error=lambda _: None, path="/admin/products/", params={"page_size": 200})
        run_async(api.get, on_success=self._on_invoices, on_error=lambda _: None, path="/admin/distributor-invoices/", params={"page_size": 150})
        run_async(api.get, on_success=self._on_auto_vendors, on_error=lambda _: None, path="/inventory/procurement/low-stock-vendors/", params={"store_id": sid} if sid else None)
        run_async(api.get, on_success=self._on_srets, on_error=lambda _: None, path="/accounting/supplier-returns/", params={"store_id": sid} if sid else None)

    def _on_srets(self, data):
        rows = (data or {}).get("supplier_returns") if isinstance(data, dict) else []
        self.sret_tbl.setRowCount(len(rows))
        for i, r in enumerate(rows):
            set_cell(self.sret_tbl, i, 0, r.get("debit_note_number") or "", bold=True)
            set_cell(self.sret_tbl, i, 1, str(r.get("created_at") or "")[:10])
            set_cell(self.sret_tbl, i, 2, r.get("vendor_name") or "—")
            set_cell(self.sret_tbl, i, 3, r.get("item_name") or "—", bold=True)
            set_cell(self.sret_tbl, i, 4, f"{float(r.get('quantity') or 0):g}", align_right=True)
            set_cell(self.sret_tbl, i, 5, fmt_inr(r.get("unit_cost") or 0), align_right=True)
            set_cell(self.sret_tbl, i, 6, fmt_inr(r.get("total_amount") or 0), align_right=True, bold=True, color="#DC2626")
            set_cell(self.sret_tbl, i, 7, r.get("reason") or "")

    def _create_supplier_return(self):
        if not self.vendors:
            show_error(self, "Add Supplier First", "Create a supplier before issuing a Debit Note.")
            return
        dlg = FreeDialog(self)
        dlg.setWindowTitle("New Supplier Return / Debit Note")
        dlg.setFixedWidth(450)
        fl = QFormLayout(dlg)
        fl.setContentsMargins(20, 18, 20, 18)
        v_cb = QComboBox()
        for v in self.vendors:
            v_cb.addItem(str(v.get("name") or f"Vendor #{v.get('id')}"), v.get("id"))
        nm = QLineEdit(); nm.setPlaceholderText("Item name")
        bc = QLineEdit(); bc.setPlaceholderText("Barcode (optional)")
        qty = QDoubleSpinBox(); qty.setRange(0.01, 999999); qty.setDecimals(3); qty.setValue(1)
        cost = QDoubleSpinBox(); cost.setRange(0.01, 9999999); cost.setDecimals(2); cost.setPrefix("₹")
        rsn = QLineEdit("Damaged / Expired")
        fl.addRow("Supplier:", v_cb)
        fl.addRow("Item Name *:", nm)
        fl.addRow("Barcode:", bc)
        fl.addRow("Return Qty:", qty)
        fl.addRow("Unit Cost ₹:", cost)
        fl.addRow("Reason:", rsn)
        br = QHBoxLayout(); br.addStretch()
        br.addWidget(make_btn("Cancel", "", dlg.reject))
        br.addWidget(make_btn("Issue Debit Note", "DangerBtn", dlg.accept))
        fl.addRow(br)
        if dlg.exec():
            if not nm.text().strip():
                show_error(self, "Validation", "Item name is required.")
                return
            run_async(
                api.post,
                on_success=lambda r: (show_info(self, "Debit Note Issued", f"{(r or {}).get('debit_note_number')} posted ({fmt_inr((r or {}).get('total_amount') or 0)})."), self.on_show()),
                on_error=lambda m: show_error(self, "Error", m),
                path="/accounting/supplier-returns/",
                json_body={
                    "store_id": load_config().get("active_store_id"),
                    "vendor_id": v_cb.currentData(),
                    "item_name": nm.text().strip(),
                    "barcode": bc.text().strip(),
                    "quantity": float(qty.value()),
                    "unit_cost": float(cost.value()),
                    "reason": rsn.text().strip(),
                },
            )

    def _on_auto_vendors(self, data):
        rows = (data or {}).get("vendors") if isinstance(data, dict) else []
        self._auto_vendors = list(rows or [])
        if hasattr(self, "_auto_reorder_btn"):
            n = len(self._auto_vendors)
            self._auto_reorder_btn.setText(f"Auto-Reorder ({n})" if n else "Auto-Reorder")

    def _open_auto_reorder_dialog(self):
        dlg = FreeDialog(self)
        dlg.setWindowTitle("Suggested Low-Stock Reorders by Supplier")
        dlg.resize(700, 460)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)
        top = QHBoxLayout()
        top.addWidget(QLabel("Select a supplier below to auto-generate a Draft PO from low-stock items."))
        top.addStretch()
        tbl = make_table(["Supplier", "Low Stock Items", "Out of Stock", "Suggested Action"], stretch_cols=[0, 3])
        top.addWidget(make_table_search(tbl, "Search supplier…"))
        lay.addLayout(top)
        tbl.setRowCount(len(self._auto_vendors))
        for i, v in enumerate(self._auto_vendors):
            set_cell(tbl, i, 0, v.get("vendor_name") or v.get("name") or "—", bold=True, user_data=v)
            set_cell(tbl, i, 1, str(v.get("low_stock_count") or len(v.get("items") or [])), align_right=True)
            set_cell(tbl, i, 2, str(v.get("oos_count") or 0), align_right=True, color="#DC2626")
            set_cell(tbl, i, 3, "Ready for Auto PO")
        lay.addWidget(tbl, 1)
        br = QHBoxLayout()
        br.addStretch()
        br.addWidget(make_btn("Close", "", dlg.reject))

        def _trigger():
            vid = None
            r = tbl.currentRow()
            if r >= 0 and tbl.item(r, 0):
                v = tbl.item(r, 0).data(Qt.ItemDataRole.UserRole) or {}
                vid = v.get("vendor_id") or v.get("id")
            dlg.accept()
            self._run_auto_po(vendor_id=vid)

        br.addWidget(make_btn("Generate Auto PO", "PrimaryBtn", _trigger))
        lay.addLayout(br)
        dlg.exec()

    def _run_auto_po(self, vendor_id=None):
        sid = load_config().get("active_store_id")
        if not vendor_id and getattr(self, "_auto_vendors", None):
            v0 = self._auto_vendors[0]
            vendor_id = v0.get("vendor_id") or v0.get("id")
        if not vendor_id and self.vendors:
            vendor_id = self.vendors[0].get("id")
        if not vendor_id:
            show_error(self, "Auto PO", "Add at least one supplier before generating an Auto PO.")
            return

        def generate():
            params = {"vendor_id": vendor_id}
            if sid:
                params["store_id"] = sid
            suggestion = api.get("/inventory/procurement/auto-po/", params=params)
            items = [
                it for it in (suggestion.get("items") or [])
                if it.get("is_low_stock") and float(it.get("suggested_quantity") or 0) > 0
            ]
            if not items:
                return {"created": False, "message": "All items for this supplier have sufficient stock — no PO needed."}
            po_items = [
                {
                    "product_id": it["product_id"],
                    "quantity_ordered": float(it["suggested_quantity"]),
                    "estimated_unit_cost": float(it.get("last_cost_price") or 0),
                }
                for it in items[:50]
            ]
            res = api.post(
                "/inventory/procurement/po/",
                json_body={
                    "vendor_id": vendor_id,
                    "store_id": sid,
                    "status": "DRAFT",
                    "notes": "Auto-generated from low-stock velocity suggestions",
                    "items": po_items,
                },
            )
            return {
                "created": True,
                "po_number": (res or {}).get("po_number") or "PO",
                "count": len(po_items),
                "total": (res or {}).get("total_estimated_amount") or 0,
            }

        def on_ok(res):
            if not res.get("created"):
                show_info(self, "Auto PO", res.get("message") or "No low-stock items to reorder.")
            else:
                show_info(
                    self,
                    "Auto PO Created",
                    f"Draft PO {res['po_number']} created with {res['count']} low-stock item(s).\n"
                    f"Estimated Total: {fmt_inr(res['total'])}",
                )
            self.on_show()

        run_async(generate, on_success=on_ok, on_error=lambda m: show_error(self, "Auto PO Error", m))

    def _open_po_pdf(self):
        from ..document_printer import open_purchase_order_dialog
        row = self.po_tbl.currentRow()
        if row < 0:
            show_info(self, "Select PO", "Select a Purchase Order row first.")
            return
        po = self.po_tbl.item(row, 0).data(Qt.ItemDataRole.UserRole) or {}
        pid = po.get("po_number") or po.get("id")
        if not pid:
            return
        store = load_config().get("active_store")
        if not po.get("items"):
            run_async(
                api.get,
                on_success=lambda d: open_purchase_order_dialog((d.get("po") if isinstance(d, dict) and d.get("po") else d) or po, store=store, parent=self),
                on_error=lambda _: open_purchase_order_dialog(po, store=store, parent=self),
                path=f"/inventory/procurement/po/{pid}/",
            )
        else:
            open_purchase_order_dialog(po, store=store, parent=self)

    def _print_vendor_statement(self):
        from ..document_printer import open_vendor_statement_dialog
        row = self.v_tbl.currentRow()
        if row < 0:
            show_info(self, "Select Supplier", "Select a supplier row first.")
            return
        v = self.v_tbl.item(row, 0).data(Qt.ItemDataRole.UserRole) or {}
        vid = v.get("id")
        v_invs = [inv for inv in getattr(self, "invoices", []) if str(inv.get("vendor") or inv.get("vendor_id") or "") == str(vid) or str(inv.get("vendor_name") or "").lower() == str(v.get("name") or "").lower()]
        open_vendor_statement_dialog(v, v_invs, store=load_config().get("active_store"), parent=self)

    def _print_selected_debit_note(self):
        from ..document_printer import open_debit_note_dialog
        row = self.sret_tbl.currentRow()
        if row < 0:
            show_info(self, "Select Debit Note", "Select a supplier return / debit note row first.")
            return
        dn = self.sret_tbl.item(row, 0).data(Qt.ItemDataRole.UserRole)
        if not isinstance(dn, dict):
            dn = {
                "debit_note_number": self.sret_tbl.item(row, 0).text() if self.sret_tbl.item(row, 0) else "DN",
                "return_date": self.sret_tbl.item(row, 1).text() if self.sret_tbl.item(row, 1) else "",
                "vendor_name": self.sret_tbl.item(row, 2).text() if self.sret_tbl.item(row, 2) else "",
                "item_summary": self.sret_tbl.item(row, 3).text() if self.sret_tbl.item(row, 3) else "",
                "quantity": self.sret_tbl.item(row, 4).text() if self.sret_tbl.item(row, 4) else "1",
                "total_amount": (self.sret_tbl.item(row, 6).text() if self.sret_tbl.item(row, 6) else "0").replace("₹", "").replace(",", ""),
                "reason": self.sret_tbl.item(row, 7).text() if self.sret_tbl.item(row, 7) else "",
            }
        open_debit_note_dialog(dn, store=load_config().get("active_store"), parent=self)

    def _print_partner_settlement(self):
        from ..document_printer import open_partner_settlement_dialog
        row = self.cp_tbl.currentRow()
        if row < 0:
            show_info(self, "Select Partner", "Select a consignment partner row first.")
            return
        p = self.cp_tbl.item(row, 0).data(Qt.ItemDataRole.UserRole) or {}
        open_partner_settlement_dialog(
            {
                "id": p.get("id") or "SET",
                "vendor_name": p.get("name") or "Consignment Partner",
                "payment_mode": "UPI" if p.get("upi_id") else "BANK",
                "transaction_reference": p.get("upi_id") or "—",
                "gross_sales": float(p.get("pending_payout") or 0) + float(p.get("total_paid") or 0),
                "commission_deducted": 0.0,
                "net_payout": float(p.get("pending_payout") or 0),
                "notes": f"Pending payout: {fmt_inr(p.get('pending_payout') or 0)} · Settled to date: {fmt_inr(p.get('total_paid') or 0)}",
            },
            store=load_config().get("active_store"),
            parent=self,
        )

    def _on_vendors(self, data):
        self.vendors = unwrap_list(data)
        self.k_vendors.setText(str(len(self.vendors)))
        self._render_vendors()
        self._render_partners()

    def _render_partners(self):
        partners = [v for v in self.vendors if str(v.get("vendor_type") or "") == "CONSIGNMENT_PARTNER"]
        self.cp_tbl.setUpdatesEnabled(False)
        try:
            self.cp_tbl.setRowCount(len(partners))
            for i, v in enumerate(partners):
                act = v.get("is_active", True)
                comm = float(v.get("default_commission_percentage") or 0)
                pend = float(
                    v.get("unsettled_payable_amount")
                    if v.get("unsettled_payable_amount") is not None
                    else (v.get("unsettled_payout") or v.get("pending_payout") or 0)
                )
                paid = float(
                    v.get("settled_paid_amount")
                    if v.get("settled_paid_amount") is not None
                    else (v.get("total_settled_payout") or 0)
                )
                set_cell(self.cp_tbl, i, 0, v.get("name") or "—", bold=True, user_data=v)
                set_cell(self.cp_tbl, i, 1, v.get("phone") or "—")
                set_cell(self.cp_tbl, i, 2, f"{comm:.2f}%", align_right=True, bold=True, color="#4ADE80")
                set_cell(self.cp_tbl, i, 3, v.get("upi_id") or "—")
                set_cell(self.cp_tbl, i, 4, fmt_inr(pend), align_right=True, bold=pend > 0, color="#FBBF24" if pend > 0 else "#94A3B8")
                set_cell(self.cp_tbl, i, 5, fmt_inr(paid), align_right=True, color="#60A5FA")
                set_cell(self.cp_tbl, i, 6, "Active" if act else "Inactive", color="#059669" if act else "#94A3B8", bold=True)
        finally:
            self.cp_tbl.setUpdatesEnabled(True)

    def _selected_partner(self) -> dict | None:
        row = self.cp_tbl.currentRow()
        if row < 0:
            show_info(self, "Select Partner", "Please click a Consignment Partner row first.")
            return None
        return self.cp_tbl.item(row, 0).data(Qt.ItemDataRole.UserRole)

    def _add_consignment_partner(self):
        if VendorDialog(self, default_consignment=True).exec():
            self.on_show()

    def _open_partner_ledger(self):
        p = self._selected_partner()
        if p:
            PartnerLedgerDialog(self, p).exec()

    def _settle_partner(self):
        p = self._selected_partner()
        if p and PartnerSettleDialog(self, p).exec():
            self.on_show()

    def _render_vendors(self):
        q = self.v_search.text().strip().lower()
        rows = [
            v for v in self.vendors
            if not q
            or q in str(v.get("name") or "").lower()
            or q in str(v.get("phone") or "").lower()
            or q in str(v.get("city") or "").lower()
            or q in str(v.get("gstin") or "").lower()
            or q in str(v.get("contact_person") or "").lower()
        ]
        self.v_tbl.setUpdatesEnabled(False)
        try:
            self.v_tbl.setRowCount(len(rows))
            for i, v in enumerate(rows):
                act = v.get("is_active", True)
                set_cell(self.v_tbl, i, 0, v.get("name") or "—", bold=True, user_data=v)
                set_cell(self.v_tbl, i, 1, str(v.get("vendor_type") or "—").replace("_", " ").title())
                set_cell(self.v_tbl, i, 2, v.get("contact_person") or "—")
                set_cell(self.v_tbl, i, 3, v.get("phone") or "—")
                set_cell(self.v_tbl, i, 4, f"{int(v.get('credit_period_days') or 0)} days", align_right=True)
                set_cell(self.v_tbl, i, 5, v.get("city") or "—")
                set_cell(self.v_tbl, i, 6, v.get("gstin") or "—")
                set_cell(self.v_tbl, i, 7, "Active" if act else "Inactive", color="#059669" if act else "#94A3B8", bold=True)
        finally:
            self.v_tbl.setUpdatesEnabled(True)

    def _on_pos(self, data):
        self.pos = unwrap_list(data)
        self.k_pos.setText(str(len(self.pos)))
        self.po_tbl.setUpdatesEnabled(False)
        try:
            self.po_tbl.setRowCount(len(self.pos))
            for i, p in enumerate(self.pos):
                amt = p.get("total_estimated_amount") if p.get("total_estimated_amount") is not None else (p.get("total_amount") or 0)
                set_cell(self.po_tbl, i, 0, p.get("po_number") or f"PO-{p.get('id')}", bold=True, user_data=p)
                set_cell(self.po_tbl, i, 1, str(p.get("created_at") or "")[:10])
                set_cell(self.po_tbl, i, 2, p.get("vendor_name") or str(p.get("vendor") or "—"))
                set_cell(self.po_tbl, i, 3, str(p.get("expected_delivery_date") or "—")[:10])
                set_cell(self.po_tbl, i, 4, p.get("status") or "—", bold=True)
                set_cell(self.po_tbl, i, 5, fmt_inr(amt), align_right=True, bold=True)
        finally:
            self.po_tbl.setUpdatesEnabled(True)

    def _on_invoices(self, data):
        from datetime import date, timedelta
        self.invoices = unwrap_list(data)
        today = date.today()
        soon_cut = today + timedelta(days=7)
        total_due = overdue_amt = soon_amt = 0.0
        overdue_cnt = soon_cnt = 0
        for inv in self.invoices:
            rem = float(inv.get("remaining_amount") or inv.get("balance_due") or 0)
            total_due += rem
            if rem > 0.005:
                due_s = str(inv.get("due_date") or "")[:10]
                try:
                    dd = date.fromisoformat(due_s) if due_s else None
                except Exception:
                    dd = None
                if dd and dd < today:
                    overdue_amt += rem
                    overdue_cnt += 1
                elif dd and dd <= soon_cut:
                    soon_amt += rem
                    soon_cnt += 1
        self.k_pay.setText(fmt_inr(total_due, 0))
        if hasattr(self, "ap_aging_lbl"):
            self.ap_aging_lbl.setText(
                f"AP Aging:   Overdue: {fmt_inr(overdue_amt)} ({overdue_cnt})   ·   "
                f"Due ≤ 7d: {fmt_inr(soon_amt)} ({soon_cnt})   ·   Total Payable: {fmt_inr(total_due)}"
            )
        self.inv_tbl.setUpdatesEnabled(False)
        try:
            self.inv_tbl.setRowCount(len(self.invoices))
            for i, inv in enumerate(self.invoices):
                rem = float(inv.get("remaining_amount") or inv.get("balance_due") or 0)
                st = str(inv.get("status") or inv.get("payment_status") or "").upper()
                set_cell(self.inv_tbl, i, 0, inv.get("invoice_number") or inv.get("distributor_invoice_number") or f"#{inv.get('id')}", bold=True, user_data=inv)
                set_cell(self.inv_tbl, i, 1, inv.get("vendor_name") or str(inv.get("vendor") or "—"))
                set_cell(self.inv_tbl, i, 2, str(inv.get("due_date") or "—")[:10])
                set_cell(self.inv_tbl, i, 3, fmt_inr(inv.get("total_amount") or 0), align_right=True)
                set_cell(self.inv_tbl, i, 4, fmt_inr(rem), align_right=True, bold=rem > 0, color="#DC2626" if rem > 0 else "#059669")
                set_cell(self.inv_tbl, i, 5, st or ("PAID" if rem <= 0 else "DUE"), bold=True, color="#059669" if rem <= 0 else "#D97706")
        finally:
            self.inv_tbl.setUpdatesEnabled(True)

    def _add_vendor(self):
        if VendorDialog(self).exec():
            self.on_show()

    def _edit_vendor(self):
        row = self.v_tbl.currentRow()
        if row >= 0 and VendorDialog(self, self.v_tbl.item(row, 0).data(Qt.ItemDataRole.UserRole)).exec():
            self.on_show()

    def _create_po(self):
        if not self.vendors:
            show_error(self, "Add Supplier First", "Please add a supplier before creating a PO.")
            return
        if CreatePoDialog(self, self.vendors, self.products).exec():
            self.on_show()

    def _show_po_qr(self):
        row = self.po_tbl.currentRow()
        if row < 0:
            show_info(self, "Select PO", "Select a Purchase Order row to display its QR code.")
            return
        po = self.po_tbl.item(row, 0).data(Qt.ItemDataRole.UserRole)
        if po:
            PoQrDialog(self, po).exec()

    def _scan_verify_po(self):
        raw = self.po_scan_in.text().strip()
        if not raw:
            return
        # Support scanning either "PO:PO-XXXX|Vendor" QR or plain "PO-XXXX"
        po_num = raw.split("|", 1)[0].replace("PO:", "").strip()
        run_async(
            api.get,
            on_success=self._show_po_verify_result,
            on_error=lambda m: show_error(self, "PO Lookup Failed", m),
            path=f"/inventory/procurement/po/{po_num}/",
        )

    def _send_po_whatsapp(self):
        row = self.po_tbl.currentRow()
        if row < 0:
            show_info(self, "Select PO", "Select a Purchase Order row first.")
            return
        po = self.po_tbl.item(row, 0).data(Qt.ItemDataRole.UserRole) or {}
        pid = po.get("id") or po.get("po_number")
        if not pid:
            return
        run_async(
            api.post,
            on_success=lambda r: (show_info(self, "PO Dispatched", str((r or {}).get("message") or "PO sent via WhatsApp API.")), self.on_show()),
            on_error=lambda m: show_error(self, "WhatsApp Dispatch Failed", m),
            path=f"/inventory/procurement/po/{pid}/send-whatsapp/",
            json_body={},
        )

    def _cancel_selected_po(self):
        from ..widgets.common import confirm
        row = self.po_tbl.currentRow()
        if row < 0:
            show_info(self, "Select PO", "Select a Purchase Order row first.")
            return
        po = self.po_tbl.item(row, 0).data(Qt.ItemDataRole.UserRole) or {}
        pid = po.get("id") or po.get("po_number")
        if not pid or not confirm(self, "Cancel PO", f"Cancel Purchase Order {po.get('po_number')}?"):
            return
        run_async(
            api.patch,
            on_success=lambda _: (show_info(self, "PO Cancelled", f"Purchase Order {po.get('po_number')} cancelled."), self.on_show()),
            on_error=lambda m: show_error(self, "Cancel Failed", m),
            path=f"/inventory/procurement/po/{pid}/",
            json_body={"status": "CANCELLED"},
        )

    def _show_po_verify_result(self, data):
        po = data.get("po") if isinstance(data, dict) and data.get("po") else data
        if not isinstance(po, dict):
            show_error(self, "Not Found", "Could not read PO details.")
            return
        v_obj = po.get("vendor")
        v_name = v_obj.get("name") if isinstance(v_obj, dict) else (po.get("vendor_name") or "—")
        items = po.get("items") or []
        summary = "\n".join(f"• {it.get('product_name') or 'Item'} — Ordered: {it.get('quantity_ordered', 0)} (Rec: {it.get('quantity_received', 0)})" for it in items[:15])
        show_info(
            self,
            f"PO Verified — {po.get('po_number')}",
            f"Vendor: {v_name}\nStatus: {po.get('status')}\n"
            f"Total: {fmt_inr(po.get('total_estimated_amount') if po.get('total_estimated_amount') is not None else (po.get('total_amount') or 0))}\n\nLine Items:\n{summary or '(no line items)'}\n\n"
            "Open 'Inventory & GRN → Inbound / GRN Receive' to commit delivered stock.",
        )

    def _pay_vendor_inv(self):
        row = self.inv_tbl.currentRow()
        if row < 0:
            show_info(self, "Select Invoice", "Select a distributor invoice row first.")
            return
        inv = self.inv_tbl.item(row, 0).data(Qt.ItemDataRole.UserRole)
        if inv and VendorPaymentDialog(self, inv).exec():
            self.on_show()
