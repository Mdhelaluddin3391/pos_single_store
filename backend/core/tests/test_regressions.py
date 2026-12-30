import io
from decimal import Decimal

import openpyxl
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from catalog.models import Category, Brand, Product, StoreProduct
from catalog.pricing_services import resolve_store_product_and_price
from delivery.models import RiderProfile, Delivery
from inventory.models import Inventory, InventoryBatch
from orders.models import Order, OrderPayment, Package
from users.models import Address
from warehouse.models import Tenant, Store, Zone, Rack, Shelf, Bin


User = get_user_model()


class AuditRegressionSuiteTests(APITestCase):
    def setUp(self):
        self.store_a = Store.objects.create(
            name='Suite Store A',
            address='101 Suite A Road',
            short_code='SSA',
            latitude=Decimal('22.572600'),
            longitude=Decimal('88.363900'),
            delivery_radius_km=Decimal('10.00'),
            delivery_status='OPEN',
            is_active=True,
        )
        self.store_b = Store.objects.create(
            name='Suite Store B',
            address='202 Suite B Road',
            short_code='SSB',
            latitude=Decimal('28.613900'),
            longitude=Decimal('77.209000'),
            delivery_radius_km=Decimal('10.00'),
            delivery_status='OPEN',
            is_active=True,
        )
        self.admin = User.objects.create_user(
            phone='9000011101',
            email='suite_admin@exidash.test',
            password='pass1234',
            role='ADMIN',
            is_staff=True,
            is_superuser=True,
            store=self.store_a,
        )
        self.customer = User.objects.create_user(
            phone='9000011102',
            email='suite_cust@exidash.test',
            password='pass1234',
            role='CUSTOMER',
            name='Suite Customer',
        )
        self.rider_user = User.objects.create_user(
            phone='9000011103',
            email='suite_rider@exidash.test',
            password='pass1234',
            role='RIDER',
            name='Suite Rider',
            store=self.store_a,
        )
        self.rider = RiderProfile.objects.create(user=self.rider_user, is_online=False)

        zone_a = Zone.objects.create(store=self.store_a, name='Zone A', code='ZA')
        rack_a = Rack.objects.create(zone=zone_a, rack_number=1)
        shelf_a = Shelf.objects.create(rack=rack_a, shelf_code='S1', level=1)
        self.bin_a = Bin.objects.create(shelf=shelf_a, bin_number=1)
        self.bin_a_2 = Bin.objects.create(shelf=shelf_a, bin_number=2)

        zone_b = Zone.objects.create(store=self.store_b, name='Zone B', code='ZB')
        rack_b = Rack.objects.create(zone=zone_b, rack_number=1)
        shelf_b = Shelf.objects.create(rack=rack_b, shelf_code='S1', level=1)
        self.bin_b = Bin.objects.create(shelf=shelf_b, bin_number=1)

        self.brand = Brand.objects.create(name='SuiteBrand')
        self.cat_root = Category.objects.create(name='Suite Root Cat')
        self.cat_mid = Category.objects.create(name='Suite Mid Cat', parent=self.cat_root)
        self.cat_leaf = Category.objects.create(name='Suite Leaf Cat', parent=self.cat_mid)

        self.client.force_authenticate(user=self.admin)

    def test_excel_templates_text_format_and_unprefixed_sku(self):
        sku_res = self.client.get('/api/admin/catalog/bulk_import/template/')
        self.assertEqual(sku_res.status_code, status.HTTP_200_OK)
        wb_sku = openpyxl.load_workbook(io.BytesIO(sku_res.content))
        ws_sku = wb_sku['Products']
        headers_sku = [cell.value for cell in ws_sku[1]]
        sku_col_idx = headers_sku.index('sku') + 1
        barcode_col_idx = headers_sku.index('barcode') + 1
        self.assertEqual(ws_sku.cell(row=2, column=sku_col_idx).value, '8901234567890')
        self.assertEqual(ws_sku.cell(row=2, column=sku_col_idx).number_format, '@')
        self.assertEqual(ws_sku.cell(row=2, column=barcode_col_idx).number_format, '@')

        fmcg_res = self.client.get('/api/admin/fmcg-master/bulk_import/template/')
        self.assertEqual(fmcg_res.status_code, status.HTTP_200_OK)
        wb_fmcg = openpyxl.load_workbook(io.BytesIO(fmcg_res.content))
        ws_fmcg = wb_fmcg.active
        headers_fmcg = [cell.value for cell in ws_fmcg[1]]
        for col_name in ('gtin', 'fssai_license', 'hsn_code'):
            if col_name in headers_fmcg:
                col_idx = headers_fmcg.index(col_name) + 1
                self.assertEqual(ws_fmcg.cell(row=2, column=col_idx).number_format, '@')

    def test_loose_variant_inbound_and_check_barcode_stock_unit(self):
        parent = Product.objects.create(
            name='Suite Loose Atta Bulk',
            category=self.cat_leaf,
            mrp=Decimal('120.00'),
            net_quantity=Decimal('1.00'),
            unit='kg',
            sku='8909900011001',
            barcode='8909900011001',
            is_loose_item=True,
            sku_status='LIVE',
            is_active=True,
        )
        child = Product.objects.create(
            name='Suite Loose Atta 500g',
            category=self.cat_leaf,
            parent_product=parent,
            mrp=Decimal('60.00'),
            net_quantity=Decimal('500.00'),
            unit='g',
            sku='8909900011002',
            barcode='8909900011002',
            is_loose_item=True,
            sku_status='LIVE',
            is_active=True,
        )

        inbound_res = self.client.post(
            '/api/inventory/inventory/inbound/',
            {
                'store_id': self.store_a.id,
                'product_id': child.id,
                'total_quantity': '4',
                'mrp': '50.00',
                'total_price': '160.00',
                'bin_location': self.bin_a.barcode,
                'expiry_date': (timezone.now().date() + timezone.timedelta(days=180)).isoformat(),
                'batch_number': 'LOOSE-B-001',
            },
            format='json',
        )
        self.assertEqual(inbound_res.status_code, status.HTTP_200_OK, msg=inbound_res.data)
        inv = Inventory.objects.get(store=self.store_a, product=parent, bin=self.bin_a)
        self.assertEqual(inv.on_hand, Decimal('2.000'))
        self.assertEqual(inv.batch.mrp, Decimal('100.00'))

        chk_res = self.client.get(
            f'/api/inventory/inventory/check_barcode/?barcode={child.barcode}&store_id={self.store_a.id}'
        )
        self.assertEqual(chk_res.status_code, status.HTTP_200_OK)
        self.assertEqual(chk_res.data.get('stock_unit'), 'kg')

    def test_multi_batch_move_bin_consolidation(self):
        prod = Product.objects.create(
            name='Suite MultiBatch Oil',
            category=self.cat_leaf,
            mrp=Decimal('150.00'),
            net_quantity=Decimal('1.00'),
            unit='L',
            sku='8909900022001',
            barcode='8909900022001',
            sku_status='LIVE',
            is_active=True,
        )
        b1 = InventoryBatch.objects.create(product=prod, batch_number='MB-B1', mrp=Decimal('150.00'))
        b2 = InventoryBatch.objects.create(product=prod, batch_number='MB-B2', mrp=Decimal('150.00'))
        inv1 = Inventory.objects.create(
            store=self.store_a, product=prod, batch=b1, bin=self.bin_a, on_hand=Decimal('3.000')
        )
        inv2 = Inventory.objects.create(
            store=self.store_a, product=prod, batch=b2, bin=self.bin_a, on_hand=Decimal('4.000')
        )

        move_res = self.client.post(
            f'/api/inventory/inventory/{inv1.id}/adjust/',
            {'action': 'MOVE_BIN', 'quantity': 5, 'bin_barcode': self.bin_a_2.barcode},
            format='json',
        )
        self.assertEqual(move_res.status_code, status.HTTP_200_OK, msg=move_res.data)

        inv1.refresh_from_db()
        inv2.refresh_from_db()
        self.assertEqual(inv1.on_hand, Decimal('0.000'))
        self.assertEqual(inv2.on_hand, Decimal('2.000'))
        moved_total = sum(
            i.on_hand for i in Inventory.objects.filter(store=self.store_a, product=prod, bin=self.bin_a_2)
        )
        self.assertEqual(moved_total, Decimal('5.000'))

    def test_admin_endpoints_store_product_bin_export_and_rider_settle_cash(self):
        prod = Product.objects.create(
            name='Suite Export Hierarchy Item',
            category=self.cat_leaf,
            brand=self.brand,
            mrp=Decimal('99.00'),
            sku='8909900033001',
            barcode='8909900033001',
            sku_status='LIVE',
            is_active=True,
        )
        sp = StoreProduct.objects.create(store=self.store_a, product=prod, price=Decimal('95.00'), is_active=True)

        # Ensure a second product ID has no collision unless ?by_product=true
        other_prod = Product.objects.create(
            name='Suite Unmapped Collision Target',
            category=self.cat_leaf,
            mrp=Decimal('45.00'),
            sku='8909900033002',
            barcode='8909900033002',
            sku_status='LIVE',
            is_active=True,
        )
        StoreProduct.objects.create(store=self.store_a, product=other_prod, price=Decimal('45.00'), is_active=True)
        # Try hitting endpoint with other_prod.id when it doesn't equal sp.id
        no_flag = self.client.patch(f'/api/admin/pricing/{other_prod.id}/', {'price': '44.00'}, format='json')
        if not StoreProduct.objects.filter(id=other_prod.id).exists():
            self.assertEqual(no_flag.status_code, status.HTTP_404_NOT_FOUND)
        by_prod = self.client.patch(
            f'/api/admin/pricing/{other_prod.id}/?by_product=true&store_id={self.store_a.id}',
            {'price': '42.00'},
            format='json',
        )
        self.assertEqual(by_prod.status_code, status.HTTP_200_OK, msg=by_prod.data)

        # AdminBinViewSet PATCH + store_name
        bin_patch = self.client.patch(
            f'/api/admin/locations/{self.bin_a.id}/',
            {'aisle': 'Z2', 'rack': 9, 'shelf': 'B2', 'bin': 7},
            format='json',
        )
        self.assertEqual(bin_patch.status_code, status.HTTP_200_OK, msg=bin_patch.data)
        self.assertEqual(bin_patch.data.get('store_name'), self.store_a.name)

        # BulkCatalogExportView 3-level category filter parity (returns XLSX workbook)
        exp_xlsx = self.client.get(
            f'/api/admin/catalog/bulk_import/export/?category_id={self.cat_root.id}'
        )
        self.assertEqual(exp_xlsx.status_code, status.HTTP_200_OK)
        exp_wb = openpyxl.load_workbook(io.BytesIO(exp_xlsx.content))
        exported_skus = [
            str(row[1]) for row in exp_wb['Products'].iter_rows(min_row=2, values_only=True) if row and len(row) > 1 and row[1]
        ]
        exported_barcodes = [
            str(row[0]) for row in exp_wb['Products'].iter_rows(min_row=2, values_only=True) if row and row[0]
        ]
        self.assertIn(prod.sku, exported_skus + exported_barcodes)

        # AdminRiderViewSet.settle_cash persists OrderPayment CASH
        cod_order = Order.objects.create(
            user=self.customer,
            store=self.store_a,
            total_amount=Decimal('250.00'),
            payment_method='COD',
            status='DELIVERED',
        )
        pkg = Package.objects.create(order=cod_order, barcode=f'PKG-{cod_order.order_id}', status='DISPATCHED')
        Delivery.objects.create(
            package=pkg,
            rider=self.rider,
            status='DELIVERED',
            delivered_at=timezone.now(),
        )
        settle_res = self.client.post(
            f'/api/admin/riders/{self.rider.id}/settle_cash/',
            {'amount': '150.00'},
            format='json',
        )
        self.assertEqual(settle_res.status_code, status.HTTP_200_OK, msg=settle_res.data)
        self.assertEqual(Decimal(str(settle_res.data['settled_amount'])), Decimal('150.00'))
        self.assertEqual(Decimal(str(settle_res.data['remaining_cod_expected'])), Decimal('100.00'))
        self.assertTrue(
            OrderPayment.objects.filter(order=cod_order, payment_method='CASH', amount=Decimal('150.00')).exists()
        )
        sp.delete()

    def test_store_isolation_pricing_and_order_checkout_guards(self):
        prod = Product.objects.create(
            name='Suite Isolated Milk',
            category=self.cat_leaf,
            mrp=Decimal('60.00'),
            sku='8909900044001',
            barcode='8909900044001',
            sku_status='LIVE',
            is_active=True,
        )
        StoreProduct.objects.create(store=self.store_b, product=prod, price=Decimal('55.00'), is_active=True)

        # Explicitly asking for store_a must NOT leak store_b's StoreProduct
        sp_res, eff_price, is_active = resolve_store_product_and_price(
            prod, store=self.store_a, fallback_any_store=True
        )
        self.assertIsNone(sp_res)
        self.assertFalse(is_active)

        # Now map into store_a + add inventory and verify negative tip & coupon_error
        StoreProduct.objects.create(store=self.store_a, product=prod, price=Decimal('58.00'), is_active=True)
        batch = InventoryBatch.objects.create(product=prod, batch_number='CHK-B1', mrp=Decimal('60.00'))
        Inventory.objects.create(store=self.store_a, product=prod, batch=batch, bin=self.bin_a, on_hand=Decimal('10.000'))
        addr = Address.objects.create(
            user=self.customer,
            type='Home',
            name='Suite Customer',
            phone='9000011102',
            house_no='12',
            street='Main Rd',
            city='Kolkata',
            pincode='700001',
            latitude=self.store_a.latitude,
            longitude=self.store_a.longitude,
            nearest_store=self.store_a,
        )

        self.client.force_authenticate(user=self.customer)
        preview_res = self.client.post(
            '/api/orders/checkout_preview/',
            {
                'items': [{'product_id': prod.id, 'quantity': 1}],
                'address_id': addr.id,
                'coupon_code': 'NO_SUCH_COUPON',
            },
            format='json',
        )
        self.assertEqual(preview_res.status_code, status.HTTP_200_OK, msg=preview_res.data)
        self.assertIn('coupon_error', preview_res.data)
        self.assertTrue(bool(preview_res.data['coupon_error']))

        neg_tip_res = self.client.post(
            '/api/orders/',
            {
                'items': [{'product_id': prod.id, 'quantity': 1}],
                'address_id': addr.id,
                'payment_method': 'COD',
                'delivery_tip': -10,
            },
            format='json',
        )
        self.assertEqual(neg_tip_res.status_code, status.HTTP_400_BAD_REQUEST)

        cart_res = self.client.post(
            '/api/orders/cart/add/',
            {'product_id': prod.id, 'quantity': 1},
            format='json',
            HTTP_X_STORE_ID=str(self.store_a.id),
        )
        self.assertEqual(cart_res.status_code, status.HTTP_200_OK, msg=cart_res.data)

    def test_rider_profile_toggle_online_and_store_scoped_deliveries(self):
        order_b = Order.objects.create(
            user=self.customer,
            store=self.store_b,
            total_amount=Decimal('199.00'),
            payment_method='COD',
            status='PACKING',
        )
        pkg_b = Package.objects.create(
            order=order_b, barcode=f'PKG-{order_b.order_id}', status='STAGED', staging_bin_barcode='STG-B1'
        )
        deliv_b = Delivery.objects.create(package=pkg_b, rider=None, status='ASSIGNED')

        self.client.force_authenticate(user=self.rider_user)
        toggle_res = self.client.post('/api/delivery/riders/toggle_online/', {}, format='json')
        self.assertEqual(toggle_res.status_code, status.HTTP_200_OK, msg=toggle_res.data)
        self.assertTrue(toggle_res.data['is_online'])

        me_res = self.client.get('/api/delivery/riders/me/')
        self.assertEqual(me_res.status_code, status.HTTP_200_OK)
        self.assertTrue(me_res.data['is_online'])

        # Unassigned deliveries from store_b must NOT leak to store_a rider
        delivs_res = self.client.get('/api/delivery/deliveries/')
        self.assertEqual(delivs_res.status_code, status.HTTP_200_OK)
        deliv_ids = [
            d['id'] for d in (delivs_res.data.get('results') if isinstance(delivs_res.data, dict) else delivs_res.data)
        ]
        self.assertNotIn(deliv_b.id, deliv_ids)

        earn_res = self.client.get('/api/delivery/earnings/summary/')
        self.assertEqual(earn_res.status_code, status.HTTP_200_OK, msg=earn_res.data)
        self.assertIn('today_trips', earn_res.data)


class EnterpriseAnalyticsAPITests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            phone="9990008899",
            email="analytics-admin@example.com",
            password="testpass123",
            role="ADMIN",
            is_staff=True,
            is_superuser=True,
        )
        self.store = Store.objects.create(name="Analytics Test Store", short_code="ATS", is_active=True)
        self.category = Category.objects.create(name="Staples")
        self.brand = Brand.objects.create(name="Fortune")
        self.product = Product.objects.create(
            barcode="8901234507777",
            sku="8901234507777",
            name="Fortune Sunlite Oil 1L",
            category=self.category,
            brand=self.brand,
            mrp=Decimal("150.00"),
            sku_status="LIVE",
            is_active=True,
        )
        self.batch = InventoryBatch.objects.create(product=self.product, batch_number="ATS-B1", purchase_price=Decimal("120.00"))
        Inventory.objects.create(store=self.store, product=self.product, batch=self.batch, on_hand=Decimal("50.000"))
        StoreProduct.objects.create(store=self.store, product=self.product, price=Decimal("145.00"), is_active=True)

        self.order = Order.objects.create(
            store=self.store,
            order_id="ED-ANALYTICS-TEST-1",
            invoice_number="ED-ANALYTICS-TEST-1",
            status="DELIVERED",
            payment_method="CASH",
            total_amount=Decimal("290.00"),
        )
        from orders.models import OrderItem
        OrderItem.objects.create(
            order=self.order,
            product=self.product,
            product_name=self.product.name,
            price=Decimal("145.00"),
            cost_price=Decimal("120.00"),
            quantity=2
        )
        OrderPayment.objects.create(
            order=self.order,
            payment_method="CASH",
            amount=Decimal("290.00"),
        )

        self.client.force_authenticate(user=self.admin)

    def test_analytics_endpoints_and_exports(self):
        # 1. Overview P&L
        res_ov = self.client.get(f"/api/admin/analytics/overview/?filter=today&store_id={self.store.id}")
        self.assertEqual(res_ov.status_code, 200)
        ov = res_ov.json().get('overview', {})
        self.assertEqual(ov.get('total_orders'), 1)
        self.assertEqual(ov.get('total_revenue'), 290.0)
        self.assertEqual(ov.get('cogs'), 240.0)
        self.assertEqual(ov.get('gross_profit'), 50.0)

        # 2. Brands
        res_br = self.client.get(f"/api/admin/analytics/brands/?filter=today&store_id={self.store.id}")
        self.assertEqual(res_br.status_code, 200)
        brands = res_br.json().get('brands', [])
        self.assertTrue(any(b['brand_name'] == 'Fortune' for b in brands))

        # 3. Categories
        res_cat = self.client.get(f"/api/admin/analytics/categories/?filter=today&store_id={self.store.id}")
        self.assertEqual(res_cat.status_code, 200)
        cats = res_cat.json().get('categories', [])
        self.assertTrue(any(c['category_name'] == 'Staples' for c in cats))

        # 4. SKUs
        res_sku = self.client.get(f"/api/admin/analytics/skus/?filter=today&store_id={self.store.id}")
        self.assertEqual(res_sku.status_code, 200)
        skus = res_sku.json().get('skus', [])
        self.assertTrue(any(s['barcode'] == '8901234507777' for s in skus))

        # 5. Accounting
        res_acc = self.client.get(f"/api/admin/analytics/accounting/?filter=today&store_id={self.store.id}")
        self.assertEqual(res_acc.status_code, 200)
        ledger = res_acc.json().get('ledger', {})
        self.assertIn('assets', ledger)
        self.assertEqual(ledger['assets']['cash_in_till'], 290.0)

        # 6. CSV Export
        res_exp = self.client.get(f"/api/admin/analytics/export/?type=pnl&filter=today&store_id={self.store.id}")
        self.assertEqual(res_exp.status_code, 200)
        self.assertEqual(res_exp.get('Content-Type'), 'text/csv')

    def test_distributor_supplied_items_count_toward_store_profit(self):
        """Distributor/wholesaler items with OrderItem.vendor set must count (price - cost_price) in Dashboard and Analytics."""
        from vendors.models import Vendor
        from orders.models import Order, OrderItem, OrderPayment

        distributor = Vendor.objects.create(
            name="Pran Distributor",
            phone="9988776655",
            vendor_type="COMPANY_DISTRIBUTOR",
            default_commission_percentage=Decimal("0.00"),
            is_active=True,
        )
        consignment = Vendor.objects.create(
            name="Local Partner",
            phone="9988776644",
            vendor_type="CONSIGNMENT_PARTNER",
            default_commission_percentage=Decimal("10.00"),
            is_active=True,
        )

        pl_order = Order.objects.create(
            store=self.store,
            order_id="ED-DIST-PROFIT-TEST",
            invoice_number="ED-DIST-PROFIT-TEST",
            status="DELIVERED",
            payment_method="PAY_LATER",
            total_amount=Decimal("200.00"),
        )
        # Distributor item: sell 100 - cost 80 = 20 profit
        OrderItem.objects.create(
            order=pl_order,
            product=self.product,
            product_name="Distributor Item",
            price=Decimal("100.00"),
            cost_price=Decimal("80.00"),
            quantity=1,
            vendor=distributor,
            commission_amount=Decimal("0.00"),
            vendor_payout=Decimal("0.00"),
        )
        # Consignment item: commission = 10 profit
        OrderItem.objects.create(
            order=pl_order,
            product=self.product,
            product_name="Consignment Item",
            price=Decimal("100.00"),
            cost_price=Decimal("0.00"),
            quantity=1,
            vendor=consignment,
            commission_amount=Decimal("10.00"),
            vendor_payout=Decimal("90.00"),
        )
        OrderPayment.objects.create(order=pl_order, payment_method="PAY_LATER", amount=Decimal("200.00"))

        # setUp order profit = 50.0, pl_order profit = 20.0 (distributor) + 10.0 (consignment) = 30.0
        res_dash = self.client.get(f"/api/admin/dashboard/?filter=today&store_id={self.store.id}")
        self.assertEqual(res_dash.status_code, 200)
        dash = res_dash.json()
        self.assertEqual(dash.get("gross_profit"), 80.0)
        self.assertEqual(dash.get("store_own_profit"), 70.0)
        self.assertEqual(dash.get("vendor_commission_earned"), 10.0)
        self.assertEqual(dash.get("pay_later_profit"), 30.0)
        self.assertEqual(dash.get("realized_profit"), 50.0)

        res_ov = self.client.get(f"/api/admin/analytics/overview/?filter=today&store_id={self.store.id}")
        self.assertEqual(res_ov.status_code, 200)
        ov_data = res_ov.json()
        ov = ov_data.get("overview", {})
        inv_split = ov_data.get("inventory_split", {})
        self.assertEqual(ov.get("gross_profit"), 80.0)
        self.assertEqual(inv_split.get("store_own_profit"), 70.0)
        self.assertEqual(inv_split.get("vendor_commission_earned"), 10.0)

    def test_discount_and_loyalty_analytics_and_pnl_deduction(self):
        from orders.models import Order, OrderItem, OrderPayment, PosCustomer, PosLoyaltyMilestone, PosLoyaltyRedemption

        m500 = PosLoyaltyMilestone.objects.get(spend_threshold=Decimal("500.00"))
        cust = PosCustomer.objects.create(
            phone="9876500001",
            name="Loyalty Test User",
            lifetime_eligible_spend=Decimal("600.00"),
            lifetime_eligible_profit=Decimal("90.00"),
            last_milestone_claimed=Decimal("500.00"),
        )

        # POS order: items 600, cost 480 (120 profit before discount), loyalty 30 + custom 10 = 40 discount -> net total 560, net profit 80
        pos_order = Order.objects.create(
            store=self.store,
            order_type="OFFLINE",
            customer_name=cust.name,
            customer_phone=cust.phone,
            order_id="ED-DISC-POS-1",
            invoice_number="ED-DISC-POS-1",
            status="DELIVERED",
            payment_method="CASH",
            total_amount=Decimal("560.00"),
            discount_amount=Decimal("40.00"),
            loyalty_milestone=m500,
            loyalty_discount_amount=Decimal("30.00"),
        )
        OrderItem.objects.create(
            order=pos_order,
            product=self.product,
            product_name="Fortune Oil",
            price=Decimal("100.00"),
            cost_price=Decimal("80.00"),
            quantity=6,
        )
        OrderPayment.objects.create(order=pos_order, payment_method="CASH", amount=Decimal("560.00"))
        PosLoyaltyRedemption.objects.create(
            customer=cust,
            order=pos_order,
            milestone=m500,
            milestone_threshold=Decimal("500.00"),
            discount_applied=Decimal("30.00"),
            profit_floor_pct_snapshot=Decimal("8.00"),
            lifetime_spend_snapshot=Decimal("600.00"),
            lifetime_profit_kept_snapshot=Decimal("90.00"),
            status="APPLIED",
        )

        # Online coupon order: items 200, cost 150 (50 profit before discount), coupon 20 -> net total 180, net profit 30
        online_order = Order.objects.create(
            store=self.store,
            order_type="ONLINE",
            order_id="ED-DISC-ONL-1",
            invoice_number="ED-DISC-ONL-1",
            status="DELIVERED",
            payment_method="UPI",
            total_amount=Decimal("180.00"),
            discount_amount=Decimal("20.00"),
        )
        OrderItem.objects.create(
            order=online_order,
            product=self.product,
            product_name="Fortune Oil",
            price=Decimal("100.00"),
            cost_price=Decimal("75.00"),
            quantity=2,
        )
        OrderPayment.objects.create(order=online_order, payment_method="UPI", amount=Decimal("180.00"))

        # Total discounts = 40 + 20 = 60 (Loyalty 30, POS Custom 10, Online Coupon 20)
        # setUp order profit = 50; pos_order net profit = 120 - 40 = 80; online_order net profit = 50 - 20 = 30 -> Total = 160
        res_dash = self.client.get(f"/api/admin/dashboard/?filter=today&store_id={self.store.id}")
        self.assertEqual(res_dash.status_code, 200)
        dash = res_dash.json()
        self.assertEqual(dash.get("total_discounts_granted"), 60.0)
        self.assertEqual(dash.get("loyalty_discounts_granted"), 30.0)
        self.assertEqual(dash.get("pos_custom_discounts_granted"), 10.0)
        self.assertEqual(dash.get("online_coupon_discounts_granted"), 20.0)
        self.assertEqual(dash.get("loyalty_redemptions_count"), 1)
        self.assertEqual(dash.get("gross_profit"), 160.0)

        res_ov = self.client.get(f"/api/admin/analytics/overview/?filter=today&store_id={self.store.id}")
        self.assertEqual(res_ov.status_code, 200)
        ov = res_ov.json().get("overview", {})
        self.assertEqual(ov.get("total_discounts_granted"), 60.0)
        self.assertEqual(ov.get("loyalty_discounts_granted"), 30.0)
        self.assertEqual(ov.get("pos_custom_discounts_granted"), 10.0)
        self.assertEqual(ov.get("online_coupon_discounts_granted"), 20.0)
        self.assertEqual(ov.get("gross_profit"), 160.0)

        res_disc = self.client.get(f"/api/admin/analytics/discounts/?filter=today&store_id={self.store.id}")
        self.assertEqual(res_disc.status_code, 200)
        disc_data = res_disc.json()
        self.assertEqual(disc_data["summary"]["total_discounts_granted"], 60.0)
        self.assertEqual(disc_data["summary"]["loyalty_redemptions_applied"], 1)
        self.assertEqual(len(disc_data["milestone_breakdown"]), 1)
        self.assertEqual(len(disc_data["top_loyalty_customers"]), 1)
        self.assertEqual(len(disc_data["recent_discounted_orders"]), 2)

        res_exp = self.client.get(f"/api/admin/analytics/export/?type=discounts&filter=today&store_id={self.store.id}")
        self.assertEqual(res_exp.status_code, 200)
        self.assertEqual(res_exp.get("Content-Type"), "text/csv")


class MonthlyReconciliationFlowTests(APITestCase):
    def setUp(self):
        self.store = Store.objects.create(
            name='Recon Store',
            address='100 Market St',
            short_code='RCS',
            latitude=Decimal('22.572600'),
            longitude=Decimal('88.363900'),
            delivery_radius_km=Decimal('10.00'),
            delivery_status='OPEN',
            is_active=True,
        )
        self.admin = User.objects.create_user(
            phone='9000099901',
            email='recon_admin@exidash.test',
            password='pass1234',
            role='ADMIN',
            is_staff=True,
            is_superuser=True,
            store=self.store,
        )
        self.client.force_authenticate(user=self.admin)

    def test_monthly_open_pending_count_save_lock_unlock_and_carry_forward(self):
        from core.models import MonthlyAccountReconciliation

        # Previous month has closing cash 882.75 and bank 420.00
        MonthlyAccountReconciliation.objects.create(
            store=self.store,
            period='2026-11',
            actual_closing_cash=Decimal('882.75'),
            actual_closing_bank=Decimal('420.00'),
            actual_total_closing=Decimal('1302.75'),
            status='RECONCILED_LOCKED',
        )

        # 1. Opening Dec 2026 carries forward 882.75 + 420.00 and leaves closing counts/variance as None (pending)
        res = self.client.get(f'/api/admin/monthly-reconciliations/get_or_create_period/?period=2026-12&store_id={self.store.id}')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        data = res.json()
        self.assertEqual(Decimal(str(data['opening_cash_drawer'])), Decimal('882.75'))
        self.assertEqual(Decimal(str(data['opening_bank_balance'])), Decimal('420.00'))
        self.assertIsNone(data['actual_closing_cash'])
        self.assertIsNone(data['actual_closing_bank'])
        self.assertIsNone(data['total_variance'])
        recon_id = data['id']

        # 2. Updating opening balance alone must NOT overwrite actual_closing_cash/bank to 0.00
        res_open = self.client.post(
            f'/api/admin/monthly-reconciliations/{recon_id}/save_physical_counts/',
            {'opening_cash_drawer': '1000.00', 'opening_bank_balance': '500.00'},
            format='json',
        )
        self.assertEqual(res_open.status_code, status.HTTP_200_OK)
        open_data = res_open.json()
        self.assertEqual(Decimal(str(open_data['opening_total_balance'])), Decimal('1500.00'))
        self.assertIsNone(open_data['actual_closing_cash'])
        self.assertIsNone(open_data['total_variance'])

        # 3. Locking without physical counts is rejected
        res_lock_fail = self.client.post(
            f'/api/admin/monthly-reconciliations/{recon_id}/lock_month/',
            {'audit_notes': 'Premature lock'},
            format='json',
        )
        self.assertEqual(res_lock_fail.status_code, status.HTTP_400_BAD_REQUEST)

        # 4. Enter physical cash 900.00 (short 100) and bank 500.00 (exact) via lock_month or save_physical_counts
        res_save = self.client.post(
            f'/api/admin/monthly-reconciliations/{recon_id}/save_physical_counts/',
            {'actual_closing_cash': '900.00', 'actual_closing_bank': '500.00', 'audit_notes': 'Short 100 in cash'},
            format='json',
        )
        self.assertEqual(res_save.status_code, status.HTTP_200_OK)
        save_data = res_save.json()
        self.assertEqual(Decimal(str(save_data['cash_variance'])), Decimal('-100.00'))
        self.assertEqual(Decimal(str(save_data['bank_variance'])), Decimal('0.00'))
        self.assertEqual(Decimal(str(save_data['total_variance'])), Decimal('-100.00'))

        # 5. Lock month succeeds and freezes record against sync_balances
        res_lock = self.client.post(
            f'/api/admin/monthly-reconciliations/{recon_id}/lock_month/',
            {'actual_closing_cash': '900.00', 'actual_closing_bank': '500.00', 'audit_notes': 'Verified end of month'},
            format='json',
        )
        self.assertEqual(res_lock.status_code, status.HTTP_200_OK)
        self.assertEqual(res_lock.json()['status'], 'RECONCILED_LOCKED')

        res_sync_locked = self.client.post(f'/api/admin/monthly-reconciliations/{recon_id}/sync_balances/')
        self.assertEqual(res_sync_locked.status_code, status.HTTP_400_BAD_REQUEST)

        # 6. Unlock month restores DRAFT_OPEN and allows edits again
        res_unlock = self.client.post(f'/api/admin/monthly-reconciliations/{recon_id}/unlock_month/')
        self.assertEqual(res_unlock.status_code, status.HTTP_200_OK)
        self.assertEqual(res_unlock.json()['status'], 'DRAFT_OPEN')

        res_sync_ok = self.client.post(f'/api/admin/monthly-reconciliations/{recon_id}/sync_balances/')
        self.assertEqual(res_sync_ok.status_code, status.HTTP_200_OK)

        # 7. Test Assets, Distributor Purchases, Capital Deposits, and Cash vs PayLater Returns
        from vendors.models import Vendor, DistributorInvoice
        from orders.models import PosCustomer, PayLaterLedger, CustomerReturnExchange, OrderItem
        from inventory.models import InventoryBatch

        cat = Category.objects.create(name='Test Cat')
        prod = Product.objects.create(
            name='Rice 1kg',
            category=cat,
            mrp=Decimal('100.00'),
            sku='8909990001001',
            barcode='8909990001001',
            sku_status='LIVE',
            is_active=True,
        )
        zone = Zone.objects.create(store=self.store, name='Z1', code='Z1')
        rack = Rack.objects.create(zone=zone, rack_number=1)
        shelf = Shelf.objects.create(rack=rack, shelf_code='S1', level=1)
        bin_obj = Bin.objects.create(shelf=shelf, bin_number=1)
        batch = InventoryBatch.objects.create(product=prod, batch_number='B-1', mrp=Decimal('100.00'), purchase_price=Decimal('60.00'))
        Inventory.objects.create(store=self.store, product=prod, bin=bin_obj, batch=batch, on_hand=Decimal('10.000'), quarantined=Decimal('0.000'))

        vendor = Vendor.objects.create(name='Dist Co', phone='9111122222', vendor_type='COMPANY_DISTRIBUTOR')
        # Paid 200 in CASH, unpaid 300 remaining
        DistributorInvoice.objects.create(
            vendor=vendor,
            store=self.store,
            invoice_number='INV-001',
            invoice_date=timezone.localtime(timezone.now()).date(),
            due_date=timezone.localtime(timezone.now()).date(),
            total_amount=Decimal('500.00'),
            paid_amount=Decimal('200.00'),
            payment_method='CASH',
            paid_at=timezone.now(),
        )

        # Cash order 90.00 with 45.00 return refund
        cash_order = Order.objects.create(
            user=self.admin, store=self.store,
            order_id='ED-RECON-CASH-1', invoice_number='ED-RECON-CASH-1',
            total_amount=Decimal('90.00'), payment_method='CASH', status='DELIVERED'
        )
        cash_item = OrderItem.objects.create(
            order=cash_order, product=prod, product_name=prod.name,
            quantity=2, price=Decimal('45.00'), cost_price=Decimal('30.00')
        )
        CustomerReturnExchange.objects.create(
            order=cash_order, order_item=cash_item, processed_by=self.admin,
            action='RETURN', condition='GOOD', quantity=1, refund_amount=Decimal('45.00')
        )

        # PayLater order 100.00 with Return/Refund 40.00 must NOT inflate credit recovery cash
        pl_cust = PosCustomer.objects.create(phone='9888877777', name='Udari Customer', total_due=Decimal('60.00'))
        pl_order = Order.objects.create(
            user=self.admin, store=self.store,
            order_id='ED-RECON-PL-1', invoice_number='ED-RECON-PL-1',
            order_type='OFFLINE',
            total_amount=Decimal('100.00'), payment_method='PAY_LATER', status='DELIVERED'
        )
        pl_item = OrderItem.objects.create(
            order=pl_order, product=prod, product_name=prod.name,
            quantity=1, price=Decimal('100.00'), cost_price=Decimal('60.00')
        )
        PayLaterLedger.objects.create(customer=pl_cust, order=pl_order, amount=Decimal('100.00'), type='DEBIT', description='Order debit')
        CustomerReturnExchange.objects.create(
            order=pl_order, order_item=pl_item, processed_by=self.admin,
            action='RETURN', condition='GOOD', quantity=1, refund_amount=Decimal('40.00')
        )
        PayLaterLedger.objects.create(customer=pl_cust, order=pl_order, amount=Decimal('40.00'), type='CREDIT', description='Return/Refund (1x) for Item: Rice 1kg')

        # Add other capital deposit (cash 100, bank 50)
        res_dep = self.client.post(
            f'/api/admin/monthly-reconciliations/{recon_id}/save_physical_counts/',
            {'inflow_other_cash': '100.00', 'inflow_other_bank': '50.00'},
            format='json',
        )
        self.assertEqual(res_dep.status_code, status.HTTP_200_OK)
        d = res_dep.json()

        # Verify Credit recovery excludes Return/Refund, closing credit is 60.00
        self.assertEqual(Decimal(str(d['inflow_pay_later_recovery'])), Decimal('0.00'))
        self.assertEqual(Decimal(str(d['closing_pay_later_outstanding'])), Decimal('60.00'))
        # Verify distributor purchase & cash refund outflows
        self.assertEqual(Decimal(str(d['outflow_stock_purchases'])), Decimal('200.00'))
        self.assertEqual(Decimal(str(d['outflow_customer_refunds'])), Decimal('45.00'))
        self.assertEqual(Decimal(str(d['total_returns_value'])), Decimal('85.00'))
        # Expected cash = opening 1000 + cash sales 90 + other_cash 100 - dist_cash 200 - refund_cash 45 = 945.00
        self.assertEqual(Decimal(str(d['expected_closing_cash'])), Decimal('945.00'))
        # Expected bank = opening 500 + other_bank 50 = 550.00
        self.assertEqual(Decimal(str(d['expected_closing_bank'])), Decimal('550.00'))
        # Stock asset = 10 * 60 = 600.00; unpaid dist payable = 300.00
        self.assertEqual(Decimal(str(d['closing_stock_asset_value'])), Decimal('600.00'))
        self.assertEqual(Decimal(str(d['closing_distributor_payables'])), Decimal('300.00'))

    def test_contra_transfers_payroll_passbook_checklist_and_shift_sync(self):
        from core.models import ExpenseCategory
        from orders.models import POSShift, PosCustomer

        period = timezone.localtime(timezone.now()).strftime('%Y-%m')
        today_str = timezone.localtime(timezone.now()).strftime('%Y-%m-%d')

        # 1. Open POS shift with 2000 float
        res_open = self.client.post('/api/admin/pos-shifts/open_shift/', {'store_id': self.store.id, 'opening_float': '2000.00'}, format='json')
        self.assertEqual(res_open.status_code, status.HTTP_201_CREATED)
        shift_id = res_open.json()['id']

        # 2. Initialize Monthly Reconciliation with opening 5000 cash, 1000 bank
        res_rec = self.client.get(f'/api/admin/monthly-reconciliations/get_or_create_period/?period={period}&store_id={self.store.id}')
        self.assertEqual(res_rec.status_code, status.HTTP_200_OK)
        recon_id = res_rec.json()['id']
        self.client.post(
            f'/api/admin/monthly-reconciliations/{recon_id}/save_physical_counts/',
            {'opening_cash_drawer': '5000.00', 'opening_bank_balance': '1000.00'},
            format='json',
        )

        # 3. Record StoreExpense (CASH_DRAWER, PAID today) -> must sync CASH_OUT to open POSShift once
        rent_cat = ExpenseCategory.objects.create(code='RENT', name='Store Room Rent', is_system_default=True)
        res_exp = self.client.post('/api/admin/expenses/', {
            'store': self.store.id,
            'category': rent_cat.id,
            'title': 'Shop Rent',
            'amount': '500.00',
            'paid_amount': '500.00',
            'billing_period': period,
            'expense_date': today_str,
            'paid_date': today_str,
            'payment_status': 'PAID',
            'payment_mode': 'CASH_DRAWER',
        }, format='json')
        self.assertEqual(res_exp.status_code, status.HTTP_201_CREATED)

        # 4. Staff Payroll: 2000 Advance (CASH_DRAWER) -> then 12000 Salary Payout (auto-deducts 2000 -> pays 10000 via BANK_TRANSFER)
        staff_user = User.objects.create_user(
            phone='9000099902', email='staff@exidash.test', password='pass1234',
            role='EMPLOYEE', name='Ramesh Staff', store=self.store,
        )
        res_adv = self.client.post('/api/admin/staff-payroll/', {
            'staff': staff_user.id,
            'entry_type': 'ADVANCE',
            'billing_period': period,
            'entry_date': today_str,
            'paid_amount': '2000.00',
            'payment_mode': 'CASH_DRAWER',
        }, format='json')
        self.assertEqual(res_adv.status_code, status.HTTP_201_CREATED)

        res_sal = self.client.post('/api/admin/staff-payroll/', {
            'staff': staff_user.id,
            'entry_type': 'SALARY_PAYOUT',
            'billing_period': period,
            'entry_date': today_str,
            'gross_salary': '12000.00',
            'payment_mode': 'BANK_TRANSFER',
            'deduct_advances': True,
        }, format='json')
        self.assertEqual(res_sal.status_code, status.HTTP_201_CREATED)
        self.assertEqual(Decimal(str(res_sal.json()['advance_deducted'])), Decimal('2000.00'))
        self.assertEqual(Decimal(str(res_sal.json()['paid_amount'])), Decimal('10000.00'))

        # 5. Contra Transfer: Cash -> Bank 1000, Owner Drawing Cash 300, Capital Added Bank 5000
        self.client.post('/api/admin/cash-transfers/', {
            'transfer_type': 'CASH_TO_BANK', 'amount': '1000.00', 'transfer_date': today_str, 'notes': 'Bank deposit'
        }, format='json')
        self.client.post('/api/admin/cash-transfers/', {
            'transfer_type': 'OWNER_DRAWING', 'account_mode': 'CASH_DRAWER', 'amount': '300.00', 'transfer_date': today_str
        }, format='json')
        self.client.post('/api/admin/cash-transfers/', {
            'transfer_type': 'CAPITAL_ADDED', 'account_mode': 'BANK', 'amount': '5000.00', 'transfer_date': today_str
        }, format='json')

        # 6. PayLater CASH recovery 400 -> syncs CASH_IN to open POSShift
        pl_cust = PosCustomer.objects.create(phone='9777766666', name='Credit Buyer', total_due=Decimal('400.00'))
        res_pl = self.client.post(f'/api/orders/pos_customers/{pl_cust.id}/receive_payment/', {
            'amount': 400, 'payment_method': 'CASH'
        }, format='json')
        self.assertEqual(res_pl.status_code, status.HTTP_200_OK)

        # Verify open POSShift expected closing cash:
        # 2000 float - 500 rent - 2000 advance - 1000 cash_to_bank - 300 drawing + 400 udari = -1400? Wait: check transactions sum
        res_shift = self.client.get('/api/admin/pos-shifts/current_shift/')
        self.assertEqual(res_shift.status_code, status.HTTP_200_OK)
        metrics = res_shift.json()['shift']['live_metrics']
        self.assertEqual(Decimal(str(metrics['cash_in'])), Decimal('400.00'))
        self.assertEqual(Decimal(str(metrics['cash_out'])), Decimal('3800.00'))

        # 7. Sync Monthly Reconciliation and verify Passbook matches expected cash & bank to the exact paisa
        res_sync = self.client.post(f'/api/admin/monthly-reconciliations/{recon_id}/sync_balances/')
        self.assertEqual(res_sync.status_code, status.HTTP_200_OK)
        rec = res_sync.json()
        # Cash: 5000 + 400 udari - 500 rent - 2000 adv - 1000 cash_to_bank - 300 drawing = 1600.00
        self.assertEqual(Decimal(str(rec['expected_closing_cash'])), Decimal('1600.00'))
        # Bank: 1000 + 5000 capital + 1000 cash_to_bank - 10000 salary = -3000.00
        self.assertEqual(Decimal(str(rec['expected_closing_bank'])), Decimal('-3000.00'))
        # OpEx total = 500 rent + 12000 salary (2000+10000) = 12500.00 (Contra & Drawings do NOT distort P&L!)
        self.assertEqual(Decimal(str(rec['total_opex_outflows'])), Decimal('12500.00'))
        self.assertEqual(Decimal(str(rec['net_profit_after_all_opex'])), Decimal('-12500.00'))

        res_pb = self.client.get(f'/api/admin/monthly-reconciliations/{recon_id}/passbook/')
        self.assertEqual(res_pb.status_code, status.HTTP_200_OK)
        self.assertEqual(Decimal(str(res_pb.json()['closing_cash'])), Decimal('1600.00'))
        self.assertEqual(Decimal(str(res_pb.json()['closing_bank'])), Decimal('-3000.00'))

        # 8. Checklist & Close Shift -> last_closing_float
        res_chk = self.client.get(f'/api/admin/monthly-reconciliations/{recon_id}/checklist/')
        self.assertEqual(res_chk.status_code, status.HTTP_200_OK)
        self.assertEqual(res_chk.json()['open_pos_shifts'], 1)

        self.client.post(f'/api/admin/pos-shifts/{shift_id}/close_shift/', {'actual_closing_cash': '1500.00'}, format='json')
        res_last = self.client.get(f'/api/admin/pos-shifts/last_closing_float/?store_id={self.store.id}')
        self.assertEqual(res_last.status_code, status.HTTP_200_OK)
        self.assertEqual(Decimal(str(res_last.json()['suggested_float'])), Decimal('1500.00'))

    def test_locked_month_blocks_expense_and_role_demotion_clears_is_staff(self):
        from core.models import MonthlyAccountReconciliation, ExpenseCategory

        period = timezone.localtime(timezone.now()).strftime('%Y-%m')
        recon = MonthlyAccountReconciliation.objects.create(store=self.store, period=period, status='RECONCILED_LOCKED')
        cat, _ = ExpenseCategory.objects.get_or_create(code='MISCELLANEOUS', defaults={'name': 'Misc'})

        res_exp = self.client.post(
            '/api/admin/expenses/',
            {
                'store': self.store.id,
                'category': cat.id,
                'title': 'Blocked Expense',
                'amount': '100.00',
                'payment_status': 'PAID',
                'payment_mode': 'CASH_DRAWER',
                'expense_date': timezone.localtime(timezone.now()).date().isoformat(),
                'billing_period': period,
            },
            format='json',
        )
        self.assertEqual(res_exp.status_code, status.HTTP_403_FORBIDDEN)
        recon.delete()

        staff_user = User.objects.create_user(
            phone='9555555555', email='demote@test.com', password='User@1234', role='EMPLOYEE', is_staff=True, name='Staff User'
        )
        res_demote = self.client.patch(
            f'/api/admin/users/{staff_user.id}/',
            {'role': 'RIDER'},
            format='json',
        )
        self.assertEqual(res_demote.status_code, status.HTTP_200_OK, res_demote.data)
        staff_user.refresh_from_db()
        self.assertEqual(staff_user.role, 'RIDER')
        self.assertFalse(staff_user.is_staff)


class CeleryHealthcheckTests(APITestCase):
    def test_has_celery_process_and_ignores_healthcheck_script(self):
        import os
        import tempfile
        from scripts.celery_healthcheck import has_celery_process

        with tempfile.TemporaryDirectory() as proc_root:
            # Self-like healthcheck command must NOT falsely count as worker or beat
            hc_dir = os.path.join(proc_root, "9001")
            os.makedirs(hc_dir)
            with open(os.path.join(hc_dir, "cmdline"), "wb") as f:
                f.write(b"python\x00/app/scripts/celery_healthcheck.py\x00worker\x00")

            self.assertFalse(has_celery_process("worker", proc_root=proc_root))
            self.assertFalse(has_celery_process("beat", proc_root=proc_root))

            # Genuine celery worker process
            worker_dir = os.path.join(proc_root, "9002")
            os.makedirs(worker_dir)
            with open(os.path.join(worker_dir, "cmdline"), "wb") as f:
                f.write(b"/usr/local/bin/celery\x00-A\x00exidash_backend\x00worker\x00-l\x00info\x00")

            self.assertTrue(has_celery_process("worker", proc_root=proc_root))
            self.assertFalse(has_celery_process("beat", proc_root=proc_root))

            # Genuine celery beat process
            beat_dir = os.path.join(proc_root, "9003")
            os.makedirs(beat_dir)
            with open(os.path.join(beat_dir, "cmdline"), "wb") as f:
                f.write(b"celery\x00-A\x00exidash_backend\x00beat\x00-l\x00info\x00")

            self.assertTrue(has_celery_process("beat", proc_root=proc_root))

    def test_check_redis_broker_ping_pong_and_failure(self):
        import socket
        import threading
        from scripts.celery_healthcheck import check_redis_broker

        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(2)
        port = srv.getsockname()[1]

        def serve():
            try:
                conn, _ = srv.accept()
                data = conn.recv(128)
                if b"PING" in data:
                    conn.sendall(b"+PONG\r\n")
                conn.close()
            except OSError:
                pass

        t = threading.Thread(target=serve, daemon=True)
        t.start()
        try:
            self.assertTrue(check_redis_broker(f"redis://127.0.0.1:{port}/0", timeout=1.0))
        finally:
            srv.close()
            t.join(timeout=1.0)

        # Closed port should cleanly fail without raising or hanging
        self.assertFalse(check_redis_broker(f"redis://127.0.0.1:{port}/0", timeout=0.5))


class TenantBoundaryTests(APITestCase):
    def setUp(self):
        self.tenant_a = Tenant.objects.create(name='Tenant A', slug='tenant-a')
        self.tenant_b = Tenant.objects.create(name='Tenant B', slug='tenant-b')
        self.store_a1 = Store.objects.create(
            name='Tenant A Store 1', address='A1', short_code='TA1', tenant=self.tenant_a
        )
        self.store_a2 = Store.objects.create(
            name='Tenant A Store 2', address='A2', short_code='TA2', tenant=self.tenant_a
        )
        self.store_b = Store.objects.create(
            name='Tenant B Store', address='B1', short_code='TB1', tenant=self.tenant_b
        )
        self.tenant_admin = User.objects.create_user(
            phone='9000088801',
            email='tenant_admin@exidash.test',
            password='pass1234',
            role='ADMIN',
            is_staff=True,
            store=self.store_a1,
        )

    def test_tenant_admin_is_scoped_to_own_tenant_stores(self):
        from types import SimpleNamespace
        from core.utils.stores import (
            get_user_allowed_store_ids,
            resolve_authorized_store_id,
            user_can_access_store,
        )

        self.assertEqual(
            get_user_allowed_store_ids(self.tenant_admin),
            {self.store_a1.id, self.store_a2.id},
        )
        self.assertFalse(user_can_access_store(self.tenant_admin, self.store_b.id))

        self.client.force_authenticate(user=self.tenant_admin)
        response = self.client.get('/api/admin/stores/')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        results = (
            response.data
            if isinstance(response.data, list)
            else response.data.get('results', response.data)
        )
        self.assertEqual({store['id'] for store in results}, {self.store_a1.id, self.store_a2.id})

        request = SimpleNamespace(
            user=self.tenant_admin,
            query_params={'store_id': str(self.store_b.id)},
        )
        store_id, error = resolve_authorized_store_id(request, allow_global_for_admin=True)
        self.assertIsNone(store_id)
        self.assertEqual(error.status_code, status.HTTP_403_FORBIDDEN)

        request.query_params = {'store_id': 'ALL'}
        store_id, error = resolve_authorized_store_id(request, allow_global_for_admin=True)
        self.assertIsNone(error)
        self.assertEqual(store_id, self.store_a1.id)

    def test_tenant_admin_cannot_create_store_for_another_tenant(self):
        self.client.force_authenticate(user=self.tenant_admin)
        response = self.client.post(
            '/api/admin/stores/',
            {
                'name': 'Cross Tenant Store',
                'address': 'Not A',
                'latitude': '22.5726',
                'longitude': '88.3639',
                'tenant': self.tenant_b.id,
            },
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN, response.data)
        self.assertFalse(Store.objects.filter(name='Cross Tenant Store').exists())

    def test_only_platform_admin_can_provision_tenants(self):
        self.client.force_authenticate(user=self.tenant_admin)
        response = self.client.post(
            '/api/store/tenants/',
            {'name': 'Unauthorized Tenant', 'slug': 'unauthorized-tenant'},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(Tenant.objects.filter(slug='unauthorized-tenant').exists())

        platform_admin = User.objects.create_user(
            phone='9000088802',
            email='ceo@exidash.test',
            password='pass1234',
            role='CEO',
            is_staff=True,
        )
        self.client.force_authenticate(user=platform_admin)
        response = self.client.post(
            '/api/store/tenants/',
            {'name': 'Provisioned Tenant', 'slug': 'provisioned-tenant'},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        self.assertTrue(Tenant.objects.filter(slug='provisioned-tenant').exists())
