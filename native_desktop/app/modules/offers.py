"""Dedicated Pure Native Qt 6 Offers, Discount Tiers, Loyalty Milestones, Gift Campaigns & Profit Shield App."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..api_client import api
from ..config import fmt_inr, load_config
from ..feature_flags import notify_settings_changed
from ..widgets.common import (
    FreeDialog,
    confirm,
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


class DiscountTierDialog(FreeDialog):
    def __init__(self, parent=None, tier: dict | None = None):
        super().__init__(parent)
        self.tier = tier
        self.setWindowTitle("Edit POS Discount Tier" if tier else "New POS Discount Tier")
        self.setFixedWidth(440)
        d = tier or {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(10)
        form = QFormLayout()
        self.name_in = QLineEdit(str(d.get("name") or ""))
        self.name_in.setPlaceholderText("e.g. Gold Slab ₹1000+")
        self.min_bill = QDoubleSpinBox()
        self.min_bill.setRange(1, 999999); self.min_bill.setValue(float(d.get("min_order_amount") or 500)); self.min_bill.setPrefix("₹")
        self.type_cb = QComboBox()
        self.type_cb.addItem("Flat Amount (₹)", "FLAT")
        self.type_cb.addItem("Percentage (%)", "PERCENTAGE")
        if d.get("discount_type"):
            idx = self.type_cb.findData(d.get("discount_type"))
            if idx >= 0:
                self.type_cb.setCurrentIndex(idx)
        self.val_in = QDoubleSpinBox()
        self.val_in.setRange(0.01, 999999); self.val_in.setValue(float(d.get("discount_value") or 25))
        self.cap_in = QDoubleSpinBox()
        self.cap_in.setRange(0, 999999); self.cap_in.setValue(float(d.get("max_discount_amount") or 0)); self.cap_in.setPrefix("₹")
        self.active_cb = QCheckBox("Active")
        self.active_cb.setChecked(bool(d.get("is_active", True)))
        form.addRow("Tier Name *:", self.name_in)
        form.addRow("Min Bill Amount:", self.min_bill)
        form.addRow("Discount Type:", self.type_cb)
        form.addRow("Discount Value:", self.val_in)
        form.addRow("Max Cap (optional):", self.cap_in)
        form.addRow("", self.active_cb)
        lay.addLayout(form)
        row = QHBoxLayout(); row.addStretch()
        row.addWidget(make_btn("Cancel", "", self.reject))
        self.save_btn = make_btn("Save Tier", "PrimaryBtn", self._save)
        row.addWidget(self.save_btn)
        lay.addLayout(row)

    def _save(self):
        if not self.save_btn.isEnabled():
            return
        name = self.name_in.text().strip()
        if not name:
            show_error(self, "Validation", "Tier name is required.")
            return
        payload = {
            "name": name,
            "store": load_config().get("active_store_id"),
            "min_order_amount": float(self.min_bill.value()),
            "discount_type": self.type_cb.currentData(),
            "discount_value": float(self.val_in.value()),
            "max_discount_amount": float(self.cap_in.value()) if self.cap_in.value() > 0 else None,
            "is_active": self.active_cb.isChecked(),
        }
        self.save_btn.setEnabled(False)
        if self.tier:
            run_async(api.patch, on_success=lambda _: (show_info(self, "Updated", "Discount tier updated."), self.accept()), on_error=lambda m: (self.save_btn.setEnabled(True), show_error(self, "Error", m)), path=f"/admin/pos-discount-tiers/{self.tier['id']}/", json_body=payload)
        else:
            run_async(api.post, on_success=lambda _: (show_info(self, "Saved", "Discount tier created."), self.accept()), on_error=lambda m: (self.save_btn.setEnabled(True), show_error(self, "Error", m)), path="/admin/pos-discount-tiers/", json_body=payload)


class LoyaltyMilestoneDialog(FreeDialog):
    def __init__(self, parent=None, milestone: dict | None = None):
        super().__init__(parent)
        self.milestone = milestone
        self.setWindowTitle("Edit Loyalty Milestone" if milestone else "New Loyalty Milestone")
        self.setFixedWidth(450)
        d = milestone or {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(10)
        form = QFormLayout()
        self.name_in = QLineEdit(str(d.get("name") or ""))
        self.name_in.setPlaceholderText("e.g. Silver ₹1,500 Milestone")
        self.spend_in = QDoubleSpinBox()
        self.spend_in.setRange(1, 9999999); self.spend_in.setValue(float(d.get("spend_threshold") or 1000)); self.spend_in.setPrefix("₹")
        self.min_cart = QDoubleSpinBox()
        self.min_cart.setRange(0, 999999); self.min_cart.setValue(float(d.get("min_cart_amount") or 0)); self.min_cart.setPrefix("₹")
        self.pool_in = QDoubleSpinBox()
        self.pool_in.setRange(1, 100); self.pool_in.setValue(float(d.get("profit_pool_share_pct") or 40)); self.pool_in.setSuffix(" %")
        self.cap_in = QDoubleSpinBox()
        self.cap_in.setRange(0, 999999); self.cap_in.setValue(float(d.get("max_discount_cap") or 0)); self.cap_in.setPrefix("₹")
        self.active_cb = QCheckBox("Active")
        self.active_cb.setChecked(bool(d.get("is_active", True)))
        form.addRow("Milestone Name *:", self.name_in)
        form.addRow("Lifetime Spend Goal:", self.spend_in)
        form.addRow("Min Current Bill:", self.min_cart)
        form.addRow("Profit Share Pool:", self.pool_in)
        form.addRow("Max Reward Cap:", self.cap_in)
        form.addRow("", self.active_cb)
        lay.addLayout(form)
        hint = QLabel("Only excess profit above the store's configured minimum profit floor (Shield & Rules tab) is shared.")
        hint.setWordWrap(True)
        hint.setStyleSheet("font-size: 11px; color: #64748B;")
        lay.addWidget(hint)
        row = QHBoxLayout(); row.addStretch()
        row.addWidget(make_btn("Cancel", "", self.reject))
        self.save_btn = make_btn("Save Milestone", "PrimaryBtn", self._save)
        row.addWidget(self.save_btn)
        lay.addLayout(row)

    def _save(self):
        if not self.save_btn.isEnabled():
            return
        name = self.name_in.text().strip()
        if not name:
            show_error(self, "Validation", "Name is required.")
            return
        payload = {
            "name": name,
            "store": load_config().get("active_store_id"),
            "spend_threshold": float(self.spend_in.value()),
            "min_cart_amount": float(self.min_cart.value()),
            "profit_pool_share_pct": float(self.pool_in.value()),
            "max_discount_cap": float(self.cap_in.value()) if self.cap_in.value() > 0 else None,
            "is_active": self.active_cb.isChecked(),
        }
        self.save_btn.setEnabled(False)
        if self.milestone:
            run_async(api.patch, on_success=lambda _: (show_info(self, "Updated", "Loyalty milestone updated."), self.accept()), on_error=lambda m: (self.save_btn.setEnabled(True), show_error(self, "Error", m)), path=f"/admin/pos-loyalty-milestones/{self.milestone['id']}/", json_body=payload)
        else:
            run_async(api.post, on_success=lambda _: (show_info(self, "Saved", "Loyalty milestone created."), self.accept()), on_error=lambda m: (self.save_btn.setEnabled(True), show_error(self, "Error", m)), path="/admin/pos-loyalty-milestones/", json_body=payload)


class CouponDialog(FreeDialog):
    def __init__(self, parent=None, coupon: dict | None = None):
        super().__init__(parent)
        self.coupon = coupon
        self.setWindowTitle("Edit Coupon" if coupon else "New Promo Coupon")
        self.setFixedWidth(440)
        d = coupon or {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(10)
        form = QFormLayout()
        self.code_in = QLineEdit(str(d.get("code") or ""))
        self.code_in.setPlaceholderText("e.g. WELCOME50, FEST10")
        self.type_cb = QComboBox()
        self.type_cb.addItem("Flat Amount (₹)", "FLAT")
        self.type_cb.addItem("Percentage (%)", "PERCENTAGE")
        if d.get("discount_type"):
            idx = self.type_cb.findData(d.get("discount_type"))
            if idx >= 0:
                self.type_cb.setCurrentIndex(idx)
        self.val_in = QDoubleSpinBox(); self.val_in.setRange(0.01, 999999); self.val_in.setValue(float(d.get("discount_value") or 50))
        self.min_bill = QDoubleSpinBox(); self.min_bill.setRange(0, 999999); self.min_bill.setValue(float(d.get("min_order_amount") or 0)); self.min_bill.setPrefix("₹")
        self.cap_in = QDoubleSpinBox(); self.cap_in.setRange(0, 999999); self.cap_in.setValue(float(d.get("max_discount_amount") or 0)); self.cap_in.setPrefix("₹")
        self.active_cb = QCheckBox("Active"); self.active_cb.setChecked(bool(d.get("is_active", True)))
        form.addRow("Coupon Code *:", self.code_in)
        form.addRow("Discount Type:", self.type_cb)
        form.addRow("Discount Value *:", self.val_in)
        form.addRow("Min Order Amount:", self.min_bill)
        form.addRow("Max Cap (optional):", self.cap_in)
        form.addRow("", self.active_cb)
        lay.addLayout(form)
        row = QHBoxLayout(); row.addStretch()
        row.addWidget(make_btn("Cancel", "", self.reject))
        self.save_btn = make_btn("Save Coupon", "PrimaryBtn", self._save)
        row.addWidget(self.save_btn)
        lay.addLayout(row)

    def _save(self):
        if not self.save_btn.isEnabled():
            return
        code = self.code_in.text().strip().upper()
        if not code:
            show_error(self, "Validation", "Coupon code is required.")
            return
        payload = {
            "code": code,
            "store": load_config().get("active_store_id"),
            "discount_type": self.type_cb.currentData(),
            "discount_value": float(self.val_in.value()),
            "min_order_amount": float(self.min_bill.value()),
            "max_discount_amount": float(self.cap_in.value()) if self.cap_in.value() > 0 else None,
            "is_active": self.active_cb.isChecked(),
        }
        self.save_btn.setEnabled(False)
        if self.coupon:
            run_async(api.patch, on_success=lambda _: (show_info(self, "Updated", f"Coupon {code} updated."), self.accept()), on_error=lambda m: (self.save_btn.setEnabled(True), show_error(self, "Error", m)), path=f"/admin/coupons/{self.coupon['id']}/", json_body=payload)
        else:
            run_async(api.post, on_success=lambda _: (show_info(self, "Created", f"Coupon {code} created."), self.accept()), on_error=lambda m: (self.save_btn.setEnabled(True), show_error(self, "Error", m)), path="/admin/coupons/", json_body=payload)


class GiftCampaignDialog(FreeDialog):
    """Full Create/Edit Gift Campaign — auto-links selected POS item to a catalog Product if needed."""
    def __init__(self, parent=None, pos_items: list[dict] | None = None, campaign: dict | None = None):
        super().__init__(parent)
        self.campaign = campaign
        self.setWindowTitle("Edit Gift Campaign" if campaign else "New Promotional Gift Campaign")
        self.setFixedWidth(480)
        d = campaign or {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(10)

        form = QFormLayout()
        self.name_in = QLineEdit(str(d.get("name") or ""))
        self.name_in.setPlaceholderText("e.g. Festival Free Sugar 1kg")
        self.desc_in = QLineEdit(str(d.get("description") or ""))
        self.desc_in.setPlaceholderText("Promo message shown at POS")
        self._pos_items = list(pos_items or [])
        self.prod_search = QLineEdit()
        self.prod_search.setPlaceholderText("Filter gift item by name or barcode…")
        self.prod_search.textChanged.connect(self._populate_items)
        self.prod_cb = QComboBox()
        self._populate_items()
        if d.get("gift_product"):
            # Preserve existing gift item even if not in top 200 PosItems
            matched = False
            for idx in range(self.prod_cb.count()):
                it = self.prod_cb.itemData(idx)
                if isinstance(it, dict) and it.get("linked_online_product") == d.get("gift_product"):
                    self.prod_cb.setCurrentIndex(idx)
                    matched = True
                    break
            if not matched:
                self.prod_cb.insertItem(0, f"[Current] {d.get('gift_product_name') or 'Gift Product'}", {"_keep_existing": True})
                self.prod_cb.setCurrentIndex(0)

        self.qty_in = QSpinBox(); self.qty_in.setRange(1, 50); self.qty_in.setValue(int(d.get("gift_quantity") or 1))
        self.min_bill = QDoubleSpinBox(); self.min_bill.setRange(0, 999999); self.min_bill.setValue(float(d.get("min_order_amount") or 1000)); self.min_bill.setPrefix("₹")
        self.margin_in = QDoubleSpinBox(); self.margin_in.setRange(0, 95); self.margin_in.setValue(float(d.get("target_profit_margin_pct") or 7.0)); self.margin_in.setSuffix(" %")
        self.min_prof = QDoubleSpinBox(); self.min_prof.setRange(0, 999999); self.min_prof.setValue(float(d.get("min_profit_amount") or 50)); self.min_prof.setPrefix("₹")
        self.cap_in = QSpinBox(); self.cap_in.setRange(0, 100000); self.cap_in.setValue(int(d.get("max_redemptions_total") or 0)); self.cap_in.setSpecialValueText("Unlimited")
        self.auto_cb = QCheckBox("Auto-apply at POS checkout"); self.auto_cb.setChecked(bool(d.get("auto_apply", True)))
        self.active_cb = QCheckBox("Active"); self.active_cb.setChecked(bool(d.get("is_active", True)))

        form.addRow("Campaign Name *:", self.name_in)
        form.addRow("Promo Message:", self.desc_in)
        form.addRow("Search Gift Item:", self.prod_search)
        form.addRow("Free Gift Item *:", self.prod_cb)
        form.addRow("Free Gift Qty:", self.qty_in)
        form.addRow("Min Bill Amount:", self.min_bill)
        form.addRow("Min Margin Kept:", self.margin_in)
        form.addRow("Min Profit Kept:", self.min_prof)
        form.addRow("Total Gift Cap:", self.cap_in)
        form.addRow("", self.auto_cb)
        form.addRow("", self.active_cb)
        lay.addLayout(form)

        row = QHBoxLayout(); row.addStretch()
        row.addWidget(make_btn("Cancel", "", self.reject))
        self.save_btn = make_btn("Save Campaign", "PrimaryBtn", self._save)
        row.addWidget(self.save_btn)
        lay.addLayout(row)

    def _populate_items(self):
        q = self.prod_search.text().strip().lower()
        self.prod_cb.clear()
        for it in self._pos_items:
            nm = str(it.get("name") or "")
            bc = str(it.get("barcode") or "")
            if q and q not in nm.lower() and q not in bc.lower():
                continue
            self.prod_cb.addItem(f"{nm}  ({fmt_inr(it.get('mrp') or it.get('selling_price') or 0)})", it)

    def _save(self):
        if not self.save_btn.isEnabled():
            return
        name = self.name_in.text().strip()
        if not name:
            show_error(self, "Validation", "Campaign name is required.")
            return
        picked = self.prod_cb.currentData()
        if not picked and not (self.campaign and self.campaign.get("gift_product")):
            show_error(self, "No Gift Item", "Select a store product to give free.")
            return

        snap_desc = self.desc_in.text().strip()
        snap_qty = int(self.qty_in.value())
        snap_min_bill = float(self.min_bill.value())
        snap_margin = float(self.margin_in.value())
        snap_min_prof = float(self.min_prof.value())
        snap_cap = int(self.cap_in.value()) if self.cap_in.value() > 0 else None
        snap_auto = self.auto_cb.isChecked()
        snap_active = self.active_cb.isChecked()
        snap_store_id = load_config().get("active_store_id")
        self.save_btn.setEnabled(False)

        def save_campaign():
            gift_pid = (self.campaign or {}).get("gift_product")
            if isinstance(picked, dict) and not picked.get("_keep_existing"):
                gift_pid = picked.get("linked_online_product")
                if not gift_pid:
                    res = api.post(f"/pos/items/{picked['id']}/promote_to_online/", json_body={"sku_status": "POS_ONLY"})
                    gift_pid = res.get("product_id")
            if not gift_pid:
                raise RuntimeError("Could not link gift product.")
            payload = {
                "name": name,
                "description": snap_desc,
                "store": snap_store_id,
                "channel": "OFFLINE",
                "gift_product": gift_pid,
                "gift_quantity": snap_qty,
                "min_order_amount": snap_min_bill,
                "target_profit_margin_pct": snap_margin,
                "min_profit_amount": snap_min_prof,
                "max_redemptions_total": snap_cap,
                "auto_apply": snap_auto,
                "is_active": snap_active,
            }
            if self.campaign:
                return api.patch(f"/admin/gift-campaigns/{self.campaign['id']}/", json_body=payload)
            return api.post("/admin/gift-campaigns/", json_body=payload)

        run_async(
            save_campaign,
            on_success=lambda _: (show_info(self, "Saved", f"Gift campaign '{name}' saved."), self.accept()),
            on_error=lambda m: (self.save_btn.setEnabled(True), show_error(self, "Save Failed", m)),
        )


class OffersModule(QWidget):
    """Dedicated Offers & Loyalty App — Discount Tiers, Loyalty Milestones & Gift Campaigns."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self._pos_items: list[dict] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 14, 20, 14)
        root.setSpacing(10)

        hdr, actions = make_page_header(
            "Offers, Discounts & Loyalty",
            "Discount slabs, loyalty milestones, free gift campaigns & profit shield rules",
        )
        actions.addWidget(make_btn("Refresh", "", self.on_show, icon_name="refresh"))
        root.addLayout(hdr)

        kr = QHBoxLayout()
        kr.setSpacing(10)
        c1, self.k_tiers, _ = make_kpi_card("Active Discount Tiers", "0", icon_name="tag", icon_bg="#EFF6FF", icon_fg="#172B4D")
        c2, self.k_miles, _ = make_kpi_card("Loyalty Milestones", "0", icon_name="chart", icon_bg="#ECFDF5", icon_fg="#15803D")
        c3, self.k_gifts, _ = make_kpi_card("Gift Campaigns", "0", icon_name="box", icon_bg="#FFFBEB", icon_fg="#D97706")
        c4, self.k_coupons, _ = make_kpi_card("Active Coupons", "0", icon_name="tag", icon_bg="#EEF2FF", icon_fg="#4F46E5")
        for c in (c1, c2, c3, c4):
            kr.addWidget(c, 1)
        root.addLayout(kr)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        # Tab 1: Loyalty Milestones
        t1 = QWidget(); l1 = QVBoxLayout(t1); l1.setContentsMargins(10, 10, 10, 10); l1.setSpacing(8)
        mbar = QHBoxLayout()
        mbar.addWidget(make_btn("New Milestone", "PrimaryBtn", self._add_milestone, icon_name="plus"))
        mbar.addWidget(make_btn("Edit", "", self._edit_milestone))
        mbar.addWidget(make_btn("Pause / Activate", "", lambda: self._toggle_row(self.mile_tbl, "/admin/pos-loyalty-milestones/")))
        mbar.addWidget(make_btn("Delete", "DangerBtn", lambda: self._delete_row(self.mile_tbl, "/admin/pos-loyalty-milestones/", "loyalty milestone")))
        mbar.addStretch()
        l1.addLayout(mbar)
        self.mile_tbl = make_table(["Milestone Name", "Spend Goal", "Min Bill", "Profit Share %", "Max Cap", "Used", "Status"], stretch_cols=[0])
        self.mile_tbl.doubleClicked.connect(lambda _: self._edit_milestone())
        mbar.addWidget(make_table_search(self.mile_tbl, "Search milestones…"))
        l1.addWidget(self.mile_tbl, 1)
        self.tabs.addTab(t1, "Loyalty Milestones")

        # Tab 2: Discount Tiers
        t2 = QWidget(); l2 = QVBoxLayout(t2); l2.setContentsMargins(10, 10, 10, 10); l2.setSpacing(8)
        dbar = QHBoxLayout()
        dbar.addWidget(make_btn("New Discount Tier", "PrimaryBtn", self._add_tier, icon_name="plus"))
        dbar.addWidget(make_btn("Edit", "", self._edit_tier))
        dbar.addWidget(make_btn("Pause / Activate", "", lambda: self._toggle_row(self.tier_tbl, "/admin/pos-discount-tiers/")))
        dbar.addWidget(make_btn("Delete", "DangerBtn", lambda: self._delete_row(self.tier_tbl, "/admin/pos-discount-tiers/", "discount tier")))
        dbar.addStretch()
        l2.addLayout(dbar)
        self.tier_tbl = make_table(["Tier Name", "Min Bill", "Type", "Value", "Max Cap", "Status"], stretch_cols=[0])
        self.tier_tbl.doubleClicked.connect(lambda _: self._edit_tier())
        dbar.addWidget(make_table_search(self.tier_tbl, "Search discount tiers…"))
        l2.addWidget(self.tier_tbl, 1)
        self.tabs.addTab(t2, "Discount Tiers")

        # Tab 3: Promotional Gift Campaigns
        t3 = QWidget(); l3 = QVBoxLayout(t3); l3.setContentsMargins(10, 10, 10, 10); l3.setSpacing(8)
        gbar = QHBoxLayout()
        gbar.addWidget(make_btn("New Gift Campaign", "PrimaryBtn", self._add_gift, icon_name="plus"))
        gbar.addWidget(make_btn("Edit", "", self._edit_gift))
        gbar.addWidget(make_btn("Pause / Activate", "", lambda: self._toggle_row(self.gift_tbl, "/admin/gift-campaigns/")))
        gbar.addWidget(make_btn("Delete", "DangerBtn", lambda: self._delete_row(self.gift_tbl, "/admin/gift-campaigns/", "gift campaign")))
        gbar.addStretch()
        l3.addLayout(gbar)
        self.gift_tbl = make_table(["Campaign", "Gift Item", "Min Bill", "Min Margin %", "Used / Cap", "Status"], stretch_cols=[0, 1])
        self.gift_tbl.doubleClicked.connect(lambda _: self._edit_gift())
        gbar.addWidget(make_table_search(self.gift_tbl, "Search gift campaigns…"))
        l3.addWidget(self.gift_tbl, 1)
        self.tabs.addTab(t3, "Gift Campaigns")

        # Tab 4: Promo Coupons
        t_cpn = QWidget(); l_cpn = QVBoxLayout(t_cpn); l_cpn.setContentsMargins(10, 10, 10, 10); l_cpn.setSpacing(8)
        cbar = QHBoxLayout()
        cbar.addWidget(make_btn("New Coupon", "PrimaryBtn", self._add_coupon, icon_name="plus"))
        cbar.addWidget(make_btn("Edit", "", self._edit_coupon))
        cbar.addWidget(make_btn("Pause / Activate", "", lambda: self._toggle_row(self.cpn_tbl, "/admin/coupons/")))
        cbar.addWidget(make_btn("Delete", "DangerBtn", lambda: self._delete_row(self.cpn_tbl, "/admin/coupons/", "coupon")))
        cbar.addStretch()
        l_cpn.addLayout(cbar)
        self.cpn_tbl = make_table(["Coupon Code", "Type", "Value", "Min Bill", "Max Cap", "Status"], stretch_cols=[0])
        self.cpn_tbl.doubleClicked.connect(lambda _: self._edit_coupon())
        cbar.addWidget(make_table_search(self.cpn_tbl, "Search coupons…"))
        l_cpn.addWidget(self.cpn_tbl, 1)
        self.tabs.addTab(t_cpn, "Promo Coupons")

        # Tab 5: Profit Shield & Loyalty Rules
        t4 = QScrollArea()
        t4.setWidgetResizable(True)
        t4.setFrameShape(QFrame.Shape.NoFrame)
        t4_outer = QWidget()
        t4_h = QHBoxLayout(t4_outer)
        t4_h.setContentsMargins(16, 18, 16, 20)
        t4_h.addStretch(1)
        t4_body = QWidget()
        t4_body.setMaximumWidth(780)
        l4 = QVBoxLayout(t4_body)
        l4.setContentsMargins(0, 0, 0, 0)
        l4.setSpacing(14)

        g_sh = QGroupBox("POS Loyalty && Profit Protection Rules")
        f_sh = QFormLayout(g_sh)
        f_sh.setSpacing(12)
        f_sh.setContentsMargins(16, 18, 16, 16)

        self.loy_enabled_cb = QCheckBox("Enable cumulative loyalty milestone discounts at POS checkout")
        self.loy_floor_pct = QDoubleSpinBox()
        self.loy_floor_pct.setRange(0, 50)
        self.loy_floor_pct.setDecimals(2)
        self.loy_floor_pct.setSuffix(" %")
        self.loy_floor_amt = QDoubleSpinBox()
        self.loy_floor_amt.setRange(0, 100000)
        self.loy_floor_amt.setDecimals(2)
        self.loy_floor_amt.setPrefix("₹")
        self.loy_zero_due_cb = QCheckBox("Block loyalty redemption when customer has unpaid Pay Later dues")

        sh_note = QLabel(
            "These shield limits apply across loyalty milestones, discount slabs, and promotional offers "
            "so checkout discounts never reduce profit below your minimum margin or rupee floor."
        )
        sh_note.setWordWrap(True)
        sh_note.setObjectName("MutedLabel")

        self.sh_status_lbl = QLabel("")
        self.sh_status_lbl.setWordWrap(True)
        self.sh_status_lbl.setObjectName("MutedLabel")

        f_sh.addRow("", self.loy_enabled_cb)
        f_sh.addRow("Minimum Gross Profit %:", self.loy_floor_pct)
        f_sh.addRow("Minimum Net Profit ₹:", self.loy_floor_amt)
        f_sh.addRow("", self.loy_zero_due_cb)
        f_sh.addRow("", sh_note)

        sh_btns = QHBoxLayout()
        sh_btns.addWidget(self.sh_status_lbl, 1)
        sh_btns.addWidget(make_btn("Save Shield && Rules", "PrimaryBtn", self._save_shield_rules))
        f_sh.addRow("", sh_btns)

        l4.addWidget(g_sh)
        l4.addStretch(1)
        t4_h.addWidget(t4_body, 1)
        t4_h.addStretch(1)
        t4.setWidget(t4_outer)
        self.tabs.addTab(t4, "Shield && Rules")

        # Tab 5: Redemptions & Promo ROI (wired to /admin/pos-loyalty-redemptions/ & discount analytics)
        t5 = QWidget()
        l5 = QVBoxLayout(t5)
        l5.setContentsMargins(12, 12, 12, 12)
        l5.setSpacing(8)
        self.roi_summary_lbl = QLabel("Loading Promo ROI & Loyalty Redemptions…")
        self.roi_summary_lbl.setStyleSheet(
            "background: #131E31; border: 1px solid #24344F; border-radius: 8px; "
            "padding: 7px 12px; font-size: 12px; font-weight: 700; color: #93C5FD;"
        )
        l5.addWidget(self.roi_summary_lbl)
        self.redemp_tbl = make_table(
            ["Date", "Customer", "Order #", "Milestone / Promo", "Discount Applied", "Status"],
            stretch_cols=[1, 3],
            row_height=32,
        )
        l5.addWidget(self.redemp_tbl, 1)
        self.tabs.addTab(t5, "Redemptions && ROI")

    def on_show(self):
        sid = load_config().get("active_store_id")
        sp = {"store_id": sid} if sid else None
        run_async(api.get, on_success=self._on_tiers, on_error=lambda _: None, path="/admin/pos-discount-tiers/", params=sp)
        run_async(api.get, on_success=self._on_milestones, on_error=lambda _: None, path="/admin/pos-loyalty-milestones/", params=sp)
        run_async(api.get, on_success=self._on_gifts, on_error=lambda _: None, path="/admin/gift-campaigns/", params=sp)
        run_async(api.get, on_success=self._on_coupons, on_error=lambda _: None, path="/admin/coupons/", params=sp)
        run_async(api.get, on_success=self._on_redemptions, on_error=lambda _: None, path="/admin/pos-loyalty-redemptions/", params={"page_size": 100, **(sp or {})})
        run_async(api.get, on_success=self._on_promo_roi, on_error=lambda _: None, path="/admin/analytics/discounts/", params={"filter": "30d", **(sp or {})})
        run_async(api.get, on_success=lambda d: setattr(self, "_pos_items", unwrap_list(d)), on_error=lambda _: None, path="/pos/items/", params={"page_size": 200, **({"store": sid} if sid else {})})
        if sid:
            run_async(api.get, on_success=self._on_store_loaded, on_error=lambda _: None, path=f"/admin/stores/{sid}/")

    def _on_redemptions(self, data):
        rows = unwrap_list(data)
        self.redemp_tbl.setRowCount(len(rows))
        for i, r in enumerate(rows):
            set_cell(self.redemp_tbl, i, 0, str(r.get("created_at") or "")[:16].replace("T", " "))
            set_cell(self.redemp_tbl, i, 1, r.get("customer_name") or r.get("customer_phone") or "Customer", bold=True)
            set_cell(self.redemp_tbl, i, 2, str(r.get("order_number") or r.get("order_id") or r.get("order") or "—"))
            set_cell(self.redemp_tbl, i, 3, r.get("milestone_name") or r.get("milestone") or "Loyalty Reward")
            set_cell(self.redemp_tbl, i, 4, fmt_inr(r.get("discount_applied") or r.get("discount_amount") or 0), align_right=True, bold=True, color="#4ADE80")
            set_cell(self.redemp_tbl, i, 5, str(r.get("status") or "APPLIED").upper(), bold=True)

    def _on_promo_roi(self, data):
        s = (data or {}).get("summary") if isinstance(data, dict) else {}
        if not isinstance(s, dict):
            return
        self.roi_summary_lbl.setText(
            f"Last 30D Promo ROI  ·  Total Discounts: {fmt_inr(s.get('total_discounts_granted') or 0)}  ·  "
            f"Loyalty: {fmt_inr(s.get('loyalty_discounts_granted') or 0)}  ·  "
            f"Free Gift Cost: {fmt_inr(s.get('free_gifts_cost') or 0)}  ·  "
            f"Discounted Bills: {int(s.get('discounted_orders_count') or 0)} ({float(s.get('discount_rate_pct') or 0):.2f}%)"
        )

    def _on_store_loaded(self, d):
        if not isinstance(d, dict):
            return
        en = bool(d.get("pos_loyalty_enabled", True))
        pct = float(d.get("min_profit_floor_pct") if d.get("min_profit_floor_pct") is not None else 8.0)
        amt = float(d.get("min_profit_floor_amount") or 0.0)
        zd = bool(d.get("loyalty_require_zero_due", False))
        self.loy_enabled_cb.setChecked(en)
        self.loy_floor_pct.setValue(pct)
        self.loy_floor_amt.setValue(amt)
        self.loy_zero_due_cb.setChecked(zd)
        state = "Enabled" if en else "Disabled"
        self.sh_status_lbl.setText(f"Current store rule: Loyalty {state} · Floor {pct:g}% / {fmt_inr(amt)}")

    def _save_shield_rules(self):
        sid = load_config().get("active_store_id")
        if not sid:
            show_error(self, "No Store", "No active store selected.")
            return
        payload = {
            "pos_loyalty_enabled": self.loy_enabled_cb.isChecked(),
            "min_profit_floor_pct": float(self.loy_floor_pct.value()),
            "min_profit_floor_amount": float(self.loy_floor_amt.value()),
            "loyalty_require_zero_due": self.loy_zero_due_cb.isChecked(),
        }
        run_async(
            api.patch,
            on_success=lambda r: (
                self._on_store_loaded(r) if isinstance(r, dict) else None,
                notify_settings_changed(),
                show_info(self, "Saved", "Loyalty & Profit Shield rules saved."),
            ),
            on_error=lambda m: show_error(self, "Save Failed", m),
            path=f"/admin/stores/{sid}/",
            json_body=payload,
        )

    def _on_tiers(self, data):
        rows = unwrap_list(data)
        self.k_tiers.setText(str(sum(1 for r in rows if r.get("is_active", True))))
        self.tier_tbl.setRowCount(len(rows))
        for i, r in enumerate(rows):
            set_cell(self.tier_tbl, i, 0, r.get("name") or "—", bold=True, user_data=r)
            set_cell(self.tier_tbl, i, 1, fmt_inr(r.get("min_order_amount") or 0), align_right=True)
            set_cell(self.tier_tbl, i, 2, r.get("discount_type") or "FLAT")
            val = float(r.get("discount_value") or 0)
            set_cell(self.tier_tbl, i, 3, f"{val:g}%" if r.get("discount_type") == "PERCENTAGE" else fmt_inr(val), align_right=True, bold=True)
            set_cell(self.tier_tbl, i, 4, fmt_inr(r.get("max_discount_amount")) if r.get("max_discount_amount") else "—", align_right=True)
            set_cell(self.tier_tbl, i, 5, "Active" if r.get("is_active", True) else "Paused", color="#15803D" if r.get("is_active", True) else "#94A3B8", bold=True)

    def _on_milestones(self, data):
        rows = unwrap_list(data)
        self.k_miles.setText(str(sum(1 for r in rows if r.get("is_active", True))))
        self.mile_tbl.setRowCount(len(rows))
        for i, r in enumerate(rows):
            set_cell(self.mile_tbl, i, 0, r.get("name") or "—", bold=True, user_data=r)
            set_cell(self.mile_tbl, i, 1, fmt_inr(r.get("spend_threshold") or 0), align_right=True, bold=True)
            set_cell(self.mile_tbl, i, 2, fmt_inr(r.get("min_cart_amount") or 0), align_right=True)
            set_cell(self.mile_tbl, i, 3, f"{float(r.get('profit_pool_share_pct') or 0):g}%", align_right=True)
            set_cell(self.mile_tbl, i, 4, fmt_inr(r.get("max_discount_cap")) if r.get("max_discount_cap") else "—", align_right=True)
            set_cell(self.mile_tbl, i, 5, str(int(r.get("redemptions_count") or 0)), align_right=True)
            set_cell(self.mile_tbl, i, 6, "Active" if r.get("is_active", True) else "Paused", color="#15803D" if r.get("is_active", True) else "#94A3B8", bold=True)

    def _on_gifts(self, data):
        rows = unwrap_list(data)
        self.k_gifts.setText(str(sum(1 for r in rows if r.get("is_active", True))))
        self.gift_tbl.setRowCount(len(rows))
        for i, r in enumerate(rows):
            cap = f"{r.get('times_redeemed') or 0} / {r.get('max_redemptions_total')}" if r.get("max_redemptions_total") else f"{r.get('times_redeemed') or 0} / ∞"
            set_cell(self.gift_tbl, i, 0, r.get("name") or "—", bold=True, user_data=r)
            set_cell(self.gift_tbl, i, 1, f"{r.get('gift_quantity') or 1}× {r.get('gift_product_name') or 'Gift'}")
            set_cell(self.gift_tbl, i, 2, fmt_inr(r.get("min_order_amount") or 0), align_right=True)
            set_cell(self.gift_tbl, i, 3, f"{float(r.get('target_profit_margin_pct') or 0):g}%", align_right=True)
            set_cell(self.gift_tbl, i, 4, cap, align_right=True)
            set_cell(self.gift_tbl, i, 5, "Active" if r.get("is_active", True) else "Paused", color="#15803D" if r.get("is_active", True) else "#94A3B8", bold=True)

    def _row_data(self, tbl):
        row = tbl.currentRow()
        return tbl.item(row, 0).data(Qt.ItemDataRole.UserRole) if row >= 0 else None

    def _toggle_row(self, tbl, base_path: str):
        r = self._row_data(tbl)
        if not r:
            show_info(self, "Select Row", "Select a row first.")
            return
        run_async(api.patch, on_success=lambda _: self.on_show(), on_error=lambda m: show_error(self, "Update Failed", m), path=f"{base_path}{r['id']}/", json_body={"is_active": not bool(r.get("is_active", True))})

    def _delete_row(self, tbl, base_path: str, label: str):
        r = self._row_data(tbl)
        if not r:
            show_info(self, "Select Row", "Select a row first.")
            return
        if not confirm(self, f"Delete {label.title()}", f"Delete '{r.get('name')}'?"):
            return
        run_async(api.delete, on_success=lambda _: self.on_show(), on_error=lambda m: show_error(self, "Delete Failed", m), path=f"{base_path}{r['id']}/")

    def _add_tier(self):
        if DiscountTierDialog(self).exec():
            self.on_show()

    def _edit_tier(self):
        r = self._row_data(self.tier_tbl)
        if r and DiscountTierDialog(self, r).exec():
            self.on_show()

    def _add_milestone(self):
        if LoyaltyMilestoneDialog(self).exec():
            self.on_show()

    def _edit_milestone(self):
        r = self._row_data(self.mile_tbl)
        if r and LoyaltyMilestoneDialog(self, r).exec():
            self.on_show()

    def _on_coupons(self, data):
        rows = unwrap_list(data)
        self.k_coupons.setText(str(sum(1 for r in rows if r.get("is_active", True))))
        self.cpn_tbl.setRowCount(len(rows))
        for i, r in enumerate(rows):
            set_cell(self.cpn_tbl, i, 0, str(r.get("code") or "—"), bold=True, user_data=r)
            set_cell(self.cpn_tbl, i, 1, str(r.get("discount_type") or "FLAT"))
            val = float(r.get("discount_value") or 0)
            set_cell(self.cpn_tbl, i, 2, f"{val:g}%" if r.get("discount_type") == "PERCENTAGE" else fmt_inr(val), align_right=True, bold=True)
            set_cell(self.cpn_tbl, i, 3, fmt_inr(r.get("min_order_amount") or 0), align_right=True)
            set_cell(self.cpn_tbl, i, 4, fmt_inr(r.get("max_discount_amount")) if r.get("max_discount_amount") else "—", align_right=True)
            set_cell(self.cpn_tbl, i, 5, "Active" if r.get("is_active", True) else "Paused", color="#15803D" if r.get("is_active", True) else "#94A3B8", bold=True)

    def _add_coupon(self):
        if CouponDialog(self).exec():
            self.on_show()

    def _edit_coupon(self):
        r = self._row_data(self.cpn_tbl)
        if r and CouponDialog(self, r).exec():
            self.on_show()

    def _add_gift(self):
        if GiftCampaignDialog(self, self._pos_items).exec():
            self.on_show()

    def _edit_gift(self):
        r = self._row_data(self.gift_tbl)
        if r and GiftCampaignDialog(self, self._pos_items, r).exec():
            self.on_show()
