"""Industry-standard Suppliers, Purchase Orders (with QR Code + Scan-to-Verify GRN) & Vendor Payables."""
import io
import qrcode
from PySide6.QtCore import Qt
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
    def __init__(self, parent, vendor: dict | None = None):
        super().__init__(parent)
        self.vendor = vendor
        self.setWindowTitle("Edit Supplier" if vendor else "Add Supplier")
        self.setFixedWidth(460)
        d = vendor or {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 20, 20, 20)
        form = QFormLayout()
        self.name_in = QLineEdit(str(d.get("name") or ""))
        self.type_cb = QComboBox()
        self.type_cb.addItems(["WHOLESALER_STOCKIST", "DISTRIBUTOR", "MANUFACTURER", "LOCAL_PRODUCE", "BRAND_PARTNER"])
        if d.get("vendor_type"):
            self.type_cb.setCurrentText(str(d["vendor_type"]))
        self.contact_in = QLineEdit(str(d.get("contact_person") or ""))
        self.phone_in = QLineEdit(str(d.get("phone") or ""))
        self.email_in = QLineEdit(str(d.get("email") or ""))
        self.gst_in = QLineEdit(str(d.get("gstin") or ""))
        self.city_in = QLineEdit(str(d.get("city") or ""))
        self.credit_days = QSpinBox()
        self.credit_days.setRange(0, 365)
        self.credit_days.setSuffix(" days")
        self.credit_days.setValue(int(d.get("credit_period_days") or 0))
        self.upi_in = QLineEdit(str(d.get("upi_id") or ""))
        self.bank_in = QLineEdit(str(d.get("bank_account_number") or ""))

        form.addRow("Supplier Name *:", self.name_in)
        form.addRow("Vendor Type:", self.type_cb)
        form.addRow("Contact Person:", self.contact_in)
        form.addRow("Phone *:", self.phone_in)
        form.addRow("Credit Period:", self.credit_days)
        form.addRow("GSTIN:", self.gst_in)
        form.addRow("City:", self.city_in)
        form.addRow("Email:", self.email_in)
        form.addRow("UPI ID:", self.upi_in)
        form.addRow("Bank Account No.:", self.bank_in)
        lay.addLayout(form)

        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(make_btn("Cancel", "", self.reject))
        row.addWidget(make_btn("Save Supplier", "PrimaryBtn", self._save))
        lay.addLayout(row)

    def _save(self):
        name = self.name_in.text().strip()
        if not name:
            show_error(self, "Validation", "Supplier name is required.")
            return
        payload = {
            "name": name,
            "vendor_type": self.type_cb.currentText(),
            "contact_person": self.contact_in.text().strip(),
            "phone": self.phone_in.text().strip(),
            "credit_period_days": int(self.credit_days.value()),
            "gstin": self.gst_in.text().strip(),
            "city": self.city_in.text().strip(),
            "email": self.email_in.text().strip(),
            "upi_id": self.upi_in.text().strip(),
            "bank_account_number": self.bank_in.text().strip(),
        }

        def run():
            if self.vendor and self.vendor.get("id"):
                return api.patch(f"/admin/vendors/{self.vendor['id']}/", json_body=payload)
            return api.post("/admin/vendors/", json_body=payload)

        run_async(run, on_success=lambda _: (show_info(self, "Saved", f"Supplier '{name}' saved."), self.accept()), on_error=lambda m: show_error(self, "Save Failed", m))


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
            warn = QLabel("Note: Backend POs link to Catalog Products (/admin/products/). Add a catalog product if list is empty.")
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

        sub = QLabel(f"Supplier: {vendor}\nStatus: {po.get('status') or 'CONFIRMED'}  ·  {fmt_inr(po.get('total_amount') or 0)}")
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub.setObjectName("MutedLabel")
        lay.addWidget(sub)

        qr = qrcode.make(f"PO:{po_num}|{vendor}")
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
        self.amt_in = QDoubleSpinBox(); self.amt_in.setRange(0.01, max(rem, 9999999)); self.amt_in.setDecimals(2); self.amt_in.setValue(max(0.01, rem))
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
        row.addWidget(make_btn("Record Payment", "SuccessBtn", self._submit))
        lay.addLayout(row)

    def _submit(self):
        payload = {
            "amount": float(self.amt_in.value()),
            "payment_method": self.mode_cb.currentText(),
            "transaction_reference": self.ref_in.text().strip(),
            "notes": self.note_in.text().strip(),
        }
        run_async(
            api.post,
            on_success=lambda _: (show_info(self, "Payment Recorded", f"Paid {fmt_inr(payload['amount'])} against invoice."), self.accept()),
            on_error=lambda m: show_error(self, "Payment Failed", m),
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
        self.v_search = QLineEdit(); self.v_search.setPlaceholderText("Search suppliers by name, phone, city, or GSTIN…")
        self.v_search.textChanged.connect(self._render_vendors)
        l1.addWidget(self.v_search)
        self.v_tbl = make_table(["Name", "Type", "Contact", "Phone", "Credit Days", "City", "GSTIN", "Status"], stretch_cols=[0])
        self.v_tbl.doubleClicked.connect(lambda _: self._edit_vendor())
        l1.addWidget(self.v_tbl, 1)
        self.tabs.addTab(t1, "Suppliers")

        # Tab 2: Purchase Orders + QR + Scan Verify
        t2 = QWidget(); l2 = QVBoxLayout(t2); l2.setContentsMargins(14, 14, 14, 14); l2.setSpacing(10)
        scan_row = QHBoxLayout()
        self.po_scan_in = QLineEdit()
        self.po_scan_in.setPlaceholderText("Scan or type PO QR code (e.g. PO-202612-001) to verify delivery…")
        self.po_scan_in.returnPressed.connect(self._scan_verify_po)
        scan_row.addWidget(self.po_scan_in, 1)
        scan_row.addWidget(make_btn("Verify PO", "PrimaryBtn", self._scan_verify_po))
        scan_row.addWidget(make_btn("Show PO QR Code", "", self._show_po_qr, icon_name="barcode"))
        scan_row.addWidget(make_btn("Open PO PDF", "", self._open_po_pdf))
        l2.addLayout(scan_row)
        self.po_tbl = make_table(["PO No.", "Date", "Vendor", "Expected", "Status", "Total Amount"], stretch_cols=[2])
        self.po_tbl.doubleClicked.connect(lambda _: self._show_po_qr())
        l2.addWidget(self.po_tbl, 1)
        self.tabs.addTab(t2, "Purchase Orders && QR")

        # Tab 3: Auto-Reorder Suggestions (Low Stock by Vendor)
        t_auto = QWidget(); self._auto_reorder_tab = t_auto; la = QVBoxLayout(t_auto); la.setContentsMargins(14, 14, 14, 14); la.setSpacing(8)
        ab = QHBoxLayout()
        ab.addWidget(QLabel("Low-stock and out-of-stock SKUs grouped by supplier for 1-click PO generation."))
        ab.addStretch()
        ab.addWidget(make_btn("Generate Auto POs", "PrimaryBtn", self._run_auto_po))
        la.addLayout(ab)
        self.auto_tbl = make_table(["Supplier", "Low Stock Items", "Out of Stock", "Suggested Action"], stretch_cols=[0, 3])
        ab.addWidget(make_table_search(self.auto_tbl, "Search supplier…"))
        la.addWidget(self.auto_tbl, 1)
        self.tabs.addTab(t_auto, "Auto-Reorder")

        # Tab 4: Distributor Invoices & Payables
        t3 = QWidget(); l3 = QVBoxLayout(t3); l3.setContentsMargins(14, 14, 14, 14); l3.setSpacing(10)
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
        rb.addWidget(make_btn("+ New Debit Note", "DangerBtn", self._create_supplier_return))
        lr.addLayout(rb)
        lr.addWidget(self.sret_tbl, 1)
        self.tabs.addTab(t_ret, "Returns && Debit Notes")
        self._apply_feature_flags()
        subscribe_settings_change(self._apply_feature_flags)
        self.destroyed.connect(lambda: unsubscribe_settings_change(self._apply_feature_flags))

    def _apply_feature_flags(self):
        feats = resolve_features()
        idx = self.tabs.indexOf(self._auto_reorder_tab)
        if idx >= 0:
            self.tabs.setTabVisible(idx, bool(feats.get("auto_reorder", True)))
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
        self.auto_tbl.setRowCount(len(rows))
        for i, v in enumerate(rows):
            set_cell(self.auto_tbl, i, 0, v.get("vendor_name") or v.get("name") or "—", bold=True)
            set_cell(self.auto_tbl, i, 1, str(v.get("low_stock_count") or len(v.get("items") or [])), align_right=True)
            set_cell(self.auto_tbl, i, 2, str(v.get("oos_count") or 0), align_right=True, color="#DC2626")
            set_cell(self.auto_tbl, i, 3, "Ready for Auto PO")

    def _run_auto_po(self):
        sid = load_config().get("active_store_id")
        run_async(
            api.post,
            on_success=lambda res: (show_info(self, "Auto PO", f"Auto-reorder check completed.\n{res.get('message') or ''}" if isinstance(res, dict) else "Auto PO created."), self.on_show()),
            on_error=lambda m: show_error(self, "Auto PO Error", m),
            path="/inventory/procurement/auto-po/",
            json_body={"store_id": sid},
        )

    def _open_po_pdf(self):
        row = self.po_tbl.currentRow()
        if row < 0:
            show_info(self, "Select PO", "Select a Purchase Order row first.")
            return
        po = self.po_tbl.item(row, 0).data(Qt.ItemDataRole.UserRole) or {}
        pid = po.get("id") or po.get("po_number")
        if not pid:
            return

        def dl():
            from ..config import get_app_data_dir
            data = api.download_bytes(f"/inventory/procurement/po/{pid}/pdf/")
            out_dir = get_app_data_dir() / "exports"
            out_dir.mkdir(parents=True, exist_ok=True)
            out_path = out_dir / f"PO_{pid}.pdf"
            out_path.write_bytes(data)
            return str(out_path)

        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        run_async(
            dl,
            on_success=lambda p: QDesktopServices.openUrl(QUrl.fromLocalFile(p)),
            on_error=lambda m: show_error(self, "PO PDF Failed", m),
        )

    def _on_vendors(self, data):
        self.vendors = unwrap_list(data)
        self.k_vendors.setText(str(len(self.vendors)))
        self._render_vendors()

    def _render_vendors(self):
        q = self.v_search.text().strip().lower()
        rows = [v for v in self.vendors if not q or q in str(v.get("name") or "").lower() or q in str(v.get("phone") or "").lower() or q in str(v.get("city") or "").lower()]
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

    def _on_pos(self, data):
        self.pos = unwrap_list(data)
        self.k_pos.setText(str(len(self.pos)))
        self.po_tbl.setRowCount(len(self.pos))
        for i, p in enumerate(self.pos):
            set_cell(self.po_tbl, i, 0, p.get("po_number") or f"PO-{p.get('id')}", bold=True, user_data=p)
            set_cell(self.po_tbl, i, 1, str(p.get("created_at") or "")[:10])
            set_cell(self.po_tbl, i, 2, p.get("vendor_name") or str(p.get("vendor") or "—"))
            set_cell(self.po_tbl, i, 3, str(p.get("expected_delivery_date") or "—")[:10])
            set_cell(self.po_tbl, i, 4, p.get("status") or "—", bold=True)
            set_cell(self.po_tbl, i, 5, fmt_inr(p.get("total_amount") or 0), align_right=True, bold=True)

    def _on_invoices(self, data):
        self.invoices = unwrap_list(data)
        total_due = sum(float(inv.get("remaining_amount") or inv.get("balance_due") or 0) for inv in self.invoices)
        self.k_pay.setText(fmt_inr(total_due, 0))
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

    def _show_po_verify_result(self, data):
        po = data.get("po") if isinstance(data, dict) and data.get("po") else data
        if not isinstance(po, dict):
            show_error(self, "Not Found", "Could not read PO details.")
            return
        items = po.get("items") or []
        summary = "\n".join(f"• {it.get('product_name') or 'Item'} — Ordered: {it.get('quantity_ordered', 0)}" for it in items[:15])
        show_info(
            self,
            f"PO Verified — {po.get('po_number')}",
            f"Vendor: {po.get('vendor_name') or '—'}\nStatus: {po.get('status')}\n"
            f"Total: {fmt_inr(po.get('total_amount') or 0)}\n\nLine Items:\n{summary or '(no line items)'}\n\n"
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
