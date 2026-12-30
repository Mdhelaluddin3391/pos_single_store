from datetime import date, timedelta
from decimal import Decimal
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from catalog.models import Brand, Category, Product, StoreProduct
from core.models import CashBankTransfer, ExpenseCategory, MonthlyAccountReconciliation, StoreExpense
from inventory.models import GoodsReceiptNote, GRNItem, Inventory, InventoryBatch
from orders.models import Order, OrderItem
from pos.models import PosItem
from vendors.models import Vendor
from warehouse.models import Bin, Rack, Shelf, Store, Zone

User = get_user_model()


class ModularMonolithCoreFlowTests(APITestCase):
    def setUp(self):
        self.store = Store.objects.create(
            name='Retail Hub',
            address='10 Market Road',
            short_code='RHB',
            store_type='RETAIL_STORE',
            latitude=Decimal('22.572600'),
            longitude=Decimal('88.363900'),
            delivery_radius_km=Decimal('10.00'),
            delivery_status='OPEN',
            is_active=True,
        )
        self.manager = User.objects.create_user(
            phone='9888000001',
            email='mgr_mm@exidash.test',
            password='pass1234',
            role='MANAGER',
            name='Store Manager',
            is_staff=True,
            store=self.store,
        )
        self.employee = User.objects.create_user(
            phone='9888000002',
            email='emp_mm@exidash.test',
            password='pass1234',
            role='EMPLOYEE',
            name='Store Staff',
            is_staff=True,
            store=self.store,
        )
        self.customer = User.objects.create_user(
            phone='9888000003',
            email='cust_mm@exidash.test',
            password='pass1234',
            role='CUSTOMER',
            name='Online Shopper',
        )
        zone = Zone.objects.create(store=self.store, name='Zone A', code='A')
        rack = Rack.objects.create(zone=zone, rack_number=1)
        shelf = Shelf.objects.create(rack=rack, shelf_code='S1', level=1)
        self.bin = Bin.objects.create(shelf=shelf, bin_number=1)
        self.cat = Category.objects.create(name='Groceries', level='L1')

    def test_lean_pos_item_lifecycle_checkout_and_promote(self):
        self.client.force_authenticate(user=self.manager)
        exp = (date.today() + timedelta(days=90)).isoformat()

        res = self.client.post(
            '/api/pos/items/quick_create/',
            {
                'store_id': self.store.id,
                'name': 'Counter Loose Besan 500g',
                'selling_price': '55.00',
                'purchase_price': '38.00',
                'quantity': '12',
                'expiry_date': exp,
                'unit': 'pack',
                'gst_rate': '5',
                'search_keywords': 'besan, gram flour',
            },
            format='json',
        )
        self.assertEqual(res.status_code, status.HTTP_201_CREATED, res.data)
        pos_item_id = res.data['pos_item']['id']
        barcode = res.data['barcode']
        self.assertTrue(barcode.startswith('21') and len(barcode) == 13)
        # Ensure it did NOT pollute catalog.Product
        self.assertFalse(Product.objects.filter(barcode=barcode).exists())

        # Barcode lookup & unified POS catalog include lean PosItem
        bc_res = self.client.get(f'/api/catalog/products/by_barcode/?barcode={barcode}&store_id={self.store.id}')
        self.assertEqual(bc_res.status_code, status.HTTP_200_OK)
        self.assertTrue(bc_res.data['is_pos_item'])

        # POS checkout using lean PosItem
        bill_res = self.client.post(
            '/api/orders/pos_checkout/',
            {
                'store_id': self.store.id,
                'payment_method': 'CASH',
                'items': [{'pos_item_id': pos_item_id, 'quantity': 2}],
            },
            format='json',
        )
        self.assertEqual(bill_res.status_code, status.HTTP_201_CREATED, bill_res.data)
        pos_item = PosItem.objects.get(pk=pos_item_id)
        self.assertEqual(pos_item.stock_quantity, Decimal('10.000'))
        oi = OrderItem.objects.get(order_id=bill_res.data['id'], pos_item=pos_item)
        self.assertEqual(oi.cost_price, Decimal('38.00'))
        self.assertIsNone(oi.product)

        # Promote to Online SKU
        promo = self.client.post(
            f'/api/pos/items/{pos_item_id}/promote_to_online/',
            {'category_id': self.cat.id},
            format='json',
        )
        self.assertEqual(promo.status_code, status.HTTP_200_OK, promo.data)
        self.assertTrue(promo.data['created_online_sku'])
        pos_item.refresh_from_db()
        self.assertIsNotNone(pos_item.linked_online_product)

    def test_store_staff_can_create_brand_and_receive_consignment_without_price(self):
        self.client.force_authenticate(user=self.employee)

        brand_res = self.client.post('/api/admin/brands/', {'name': 'Local Organic Farms'}, format='json')
        self.assertEqual(brand_res.status_code, status.HTTP_201_CREATED, brand_res.data)
        self.assertTrue(Brand.objects.filter(name='Local Organic Farms').exists())

        prod = Product.objects.create(
            category=self.cat,
            name='Artisan Honey 250g',
            barcode='8901112223334',
            mrp=Decimal('180.00'),
            sku_status='LIVE',
            is_active=True,
        )
        vendor = Vendor.objects.create(
            name='Village Bee Co-op',
            phone='9777111222',
            vendor_type='CONSIGNMENT_PARTNER',
            default_commission_percentage=Decimal('15.00'),
        )

        # Direct inbound & putaway for consignment partner with NO purchase price
        inb_res = self.client.post(
            '/api/inventory/inventory/inbound/',
            {
                'store_id': self.store.id,
                'product_id': prod.id,
                'vendor_id': vendor.id,
                'total_quantity': '10',
                'damaged_quantity': '0',
                'total_price': '0',
                'mrp': '180.00',
                'bin_location': self.bin.barcode,
            },
            format='json',
        )
        self.assertEqual(inb_res.status_code, status.HTTP_200_OK, inb_res.data)
        batch = InventoryBatch.objects.get(product=prod)
        self.assertEqual(batch.purchase_price, Decimal('0.00'))
        self.assertFalse(batch.cost_pending)
        # Unified GRN created and completed
        self.assertTrue(GoodsReceiptNote.objects.filter(store=self.store, vendor=vendor, status='PUTAWAY_COMPLETED').exists())
        self.assertTrue(GRNItem.objects.filter(product=prod, is_putaway_completed=True).exists())

    def test_separate_online_and_pos_hisab_and_withdrawal_purposes(self):
        self.client.force_authenticate(user=self.manager)
        period = timezone.localtime(timezone.now()).strftime('%Y-%m')
        today_date = timezone.localtime(timezone.now()).date()

        # Create one Online Order & one Offline POS Order
        Order.objects.create(
            order_type='ONLINE',
            user=self.customer,
            store=self.store,
            total_amount=Decimal('500.00'),
            payment_method='RAZORPAY',
            address_text='Online Addr',
            status='DELIVERED',
        )
        Order.objects.create(
            order_type='OFFLINE',
            cashier=self.manager,
            store=self.store,
            total_amount=Decimal('300.00'),
            payment_method='CASH',
            address_text='Store Walk-in',
            status='DELIVERED',
        )

        # Shared Rent ₹1000 split 60% Online / 40% POS
        rent_cat, _ = ExpenseCategory.objects.get_or_create(code='RENT', defaults={'name': 'Store Rent'})
        StoreExpense.objects.create(
            store=self.store,
            channel='SHARED',
            online_split_pct=Decimal('60.00'),
            category=rent_cat,
            title='Monthly Rent',
            amount=Decimal('1000.00'),
            paid_amount=Decimal('1000.00'),
            billing_period=period,
            expense_date=today_date,
            paid_date=today_date,
            payment_status='PAID',
            payment_mode='BANK_TRANSFER',
        )

        # Withdrawal without notes when purpose='OTHER' should fail validation
        bad_tr = self.client.post(
            '/api/admin/cash-transfers/',
            {
                'store': self.store.id,
                'channel': 'POS',
                'transfer_type': 'OWNER_DRAWING',
                'purpose_category': 'OTHER',
                'account_mode': 'CASH_DRAWER',
                'amount': '200.00',
                'transfer_date': today_date.isoformat(),
                'notes': '',
            },
            format='json',
        )
        self.assertEqual(bad_tr.status_code, status.HTTP_400_BAD_REQUEST)

        good_tr = self.client.post(
            '/api/admin/cash-transfers/',
            {
                'store': self.store.id,
                'channel': 'POS',
                'transfer_type': 'OWNER_DRAWING',
                'purpose_category': 'OWNER_HOUSEHOLD',
                'payee_name': 'Owner',
                'account_mode': 'CASH_DRAWER',
                'amount': '150.00',
                'transfer_date': today_date.isoformat(),
                'notes': 'Home expenses',
            },
            format='json',
        )
        self.assertEqual(good_tr.status_code, status.HTTP_201_CREATED, good_tr.data)
        self.assertTrue(good_tr.data['voucher_number'].startswith('VCH-'))

        # Fetch separate Online Hisab vs POS Hisab vs Consolidated
        on_res = self.client.get(f'/api/admin/monthly-reconciliations/get_or_create_period/?period={period}&channel=ONLINE&store_id={self.store.id}')
        pos_res = self.client.get(f'/api/admin/monthly-reconciliations/get_or_create_period/?period={period}&channel=POS&store_id={self.store.id}')
        con_res = self.client.get(f'/api/admin/monthly-reconciliations/get_or_create_period/?period={period}&channel=CONSOLIDATED&store_id={self.store.id}')

        self.assertEqual(Decimal(str(on_res.data['gross_sales_revenue'])), Decimal('500.00'))
        self.assertEqual(Decimal(str(on_res.data['outflow_room_rent'])), Decimal('600.00'))
        self.assertEqual(Decimal(str(pos_res.data['gross_sales_revenue'])), Decimal('300.00'))
        self.assertEqual(Decimal(str(pos_res.data['outflow_room_rent'])), Decimal('400.00'))
        self.assertEqual(Decimal(str(con_res.data['gross_sales_revenue'])), Decimal('800.00'))
        self.assertEqual(Decimal(str(con_res.data['outflow_room_rent'])), Decimal('1000.00'))

    def test_loose_items_pos_only_and_excluded_from_online_commerce(self):
        online_dark_store = Store.objects.create(
            name='Online Dark Store',
            address='20 Cloud Lane',
            short_code='ODS1',
            store_type='DARK_STORE',
            latitude=Decimal('22.572600'),
            longitude=Decimal('88.363900'),
            delivery_radius_km=Decimal('10.00'),
            delivery_status='OPEN',
            is_active=True,
        )
        # 1. Create packaged online SKU & loose catalog SKU
        pkg_prod = Product.objects.create(
            category=self.cat,
            name='Packaged Basmati Rice 1kg',
            barcode='8909998881111',
            sku='PKG-RICE-1K',
            mrp=Decimal('130.00'),
            net_quantity=Decimal('1.00'),
            unit='kg',
            is_loose_item=False,
            sku_status='LIVE',
            is_active=True,
        )
        StoreProduct.objects.create(store=online_dark_store, product=pkg_prod, price=Decimal('120.00'), is_active=True)

        loose_prod = Product.objects.create(
            category=self.cat,
            name='Loose Kolam Rice Bulk',
            barcode='2000000005551',
            sku='LSE-RICE-BLK',
            mrp=Decimal('70.00'),
            net_quantity=Decimal('1.00'),
            unit='kg',
            is_loose_item=True,
            sku_status='LIVE',
            is_active=True,
        )
        StoreProduct.objects.create(store=online_dark_store, product=loose_prod, price=Decimal('65.00'), is_active=True)
        StoreProduct.objects.create(store=self.store, product=loose_prod, price=Decimal('65.00'), is_active=True)
        loose_batch = InventoryBatch.objects.create(
            product=loose_prod,
            batch_number='LSE-B1',
            purchase_price=Decimal('52.00'),
            mrp=Decimal('70.00'),
        )
        Inventory.objects.create(store=self.store, product=loose_prod, batch=loose_batch, bin=self.bin, on_hand=Decimal('25.000'))

        # 2. Online customer MUST NOT see loose items in catalog list, suggestions, or barcode scan
        self.client.force_authenticate(user=self.customer)
        list_res = self.client.get(f'/api/catalog/products/?store_id={online_dark_store.id}')
        self.assertEqual(list_res.status_code, status.HTTP_200_OK)
        list_items = list_res.data.get('results', list_res.data)
        listed_ids = {p['id'] for p in list_items}
        self.assertIn(pkg_prod.id, listed_ids)
        self.assertNotIn(loose_prod.id, listed_ids)

        sugg_res = self.client.get(f'/api/catalog/products/suggestions/?store_id={online_dark_store.id}&q=Rice')
        self.assertEqual(sugg_res.status_code, status.HTTP_200_OK)
        sugg_ids = {s['id'] for s in sugg_res.data.get('suggestions', [])}
        self.assertIn(pkg_prod.id, sugg_ids)
        self.assertNotIn(loose_prod.id, sugg_ids)

        cust_bc = self.client.get(f'/api/catalog/products/by_barcode/?barcode={loose_prod.barcode}&store_id={online_dark_store.id}')
        self.assertEqual(cust_bc.status_code, status.HTTP_404_NOT_FOUND)

        online_order_res = self.client.post(
            '/api/orders/',
            {
                'store_id': self.store.id,
                'payment_method': 'COD',
                'address_text': '12 Park Street',
                'latitude': '22.572600',
                'longitude': '88.363900',
                'items': [{'product': loose_prod.id, 'quantity': 2}],
            },
            format='json',
        )
        self.assertEqual(online_order_res.status_code, status.HTTP_400_BAD_REQUEST)

        # Customer cart/add MUST reject loose items
        cart_add_res = self.client.post(
            '/api/orders/cart/add/',
            {'product_id': loose_prod.id, 'quantity': 1},
            format='json',
        )
        self.assertEqual(cart_add_res.status_code, status.HTTP_400_BAD_REQUEST)

        # 3. POS Staff: Loose PosItem creation + inbound + checkout + promote block
        self.client.force_authenticate(user=self.manager)
        pos_sugg = self.client.get(f'/api/catalog/products/suggestions/?store_id={self.store.id}&q=Rice&for_pos=1')
        self.assertEqual(pos_sugg.status_code, status.HTTP_200_OK)
        self.assertIn(loose_prod.id, {s['id'] for s in pos_sugg.data.get('suggestions', [])})

        qc = self.client.post(
            '/api/pos/items/quick_create/',
            {
                'store_id': self.store.id,
                'name': 'Loose Dal Toor Counter',
                'selling_price': '140.00',
                'purchase_price': '110.00',
                'quantity': '10',
                'unit': 'kg',
                'is_loose_item': True,
            },
            format='json',
        )
        self.assertEqual(qc.status_code, status.HTTP_201_CREATED, qc.data)
        pos_loose_id = qc.data['pos_item']['id']

        # POS suggestions include lean PosItem
        pos_item_sugg = self.client.get(f'/api/catalog/products/suggestions/?store_id={self.store.id}&q=Toor&for_pos=1')
        self.assertEqual(pos_item_sugg.status_code, status.HTTP_200_OK)
        self.assertIn(f'pos_{pos_loose_id}', {s['id'] for s in pos_item_sugg.data.get('suggestions', [])})

        # Loose PosItem inbound (e.g. 5.5 kg delivered, 0.5 kg damaged = +5.0 kg sound)
        inb = self.client.post(
            f'/api/pos/items/{pos_loose_id}/inbound/',
            {
                'store_id': self.store.id,
                'total_quantity': '5.500',
                'damaged_quantity': '0.500',
                'total_price': '660.00',
                'mrp': '145.00',
            },
            format='json',
        )
        self.assertEqual(inb.status_code, status.HTTP_200_OK, inb.data)
        self.assertEqual(Decimal(str(inb.data['pos_item']['stock_quantity'])), Decimal('15.000'))
        self.assertEqual(Decimal(str(inb.data['pos_item']['purchase_cost'])), Decimal('120.00'))

        # Loose PosItem cannot be promoted to Online SKU
        promo_block = self.client.post(f'/api/pos/items/{pos_loose_id}/promote_to_online/', {'category_id': self.cat.id}, format='json')
        self.assertEqual(promo_block.status_code, status.HTTP_400_BAD_REQUEST)

        # POS Checkout sells loose PosItem using PosPage payload style (product_id: 'pos_<id>') & loose catalog item
        pos_bill = self.client.post(
            '/api/orders/pos_checkout/',
            {
                'store_id': self.store.id,
                'payment_method': 'CASH',
                'items': [
                    {'product_id': f'pos_{pos_loose_id}', 'quantity': 2},
                    {'product_id': loose_prod.id, 'quantity': 1},
                ],
            },
            format='json',
        )
        self.assertEqual(pos_bill.status_code, status.HTTP_201_CREATED, pos_bill.data)
        self.assertEqual(PosItem.objects.get(pk=pos_loose_id).stock_quantity, Decimal('13.000'))

    def test_pos_item_vendor_inbound_and_consignment_settlement(self):
        self.client.force_authenticate(user=self.manager)
        consign_vendor = Vendor.objects.create(
            name='Daily Dairy Partner',
            phone='9777000111',
            vendor_type='CONSIGNMENT_PARTNER',
            default_commission_percentage=Decimal('10.00'),
        )
        res = self.client.post(
            '/api/pos/items/quick_create/',
            {
                'store_id': self.store.id,
                'name': 'Fresh Paneer Loose Counter',
                'selling_price': '400.00',
                'quantity': '5',
                'unit': 'kg',
                'is_loose_item': True,
                'vendor_id': consign_vendor.id,
            },
            format='json',
        )
        self.assertEqual(res.status_code, status.HTTP_201_CREATED, res.data)
        pos_id = res.data['pos_item']['id']
        self.assertEqual(res.data['pos_item']['vendor'], consign_vendor.id)
        self.assertEqual(res.data['pos_item']['vendor_name'], consign_vendor.name)

        # Inbound another batch with invoice number
        inb = self.client.post(
            f'/api/pos/items/{pos_id}/inbound/',
            {
                'store_id': self.store.id,
                'vendor_id': consign_vendor.id,
                'distributor_invoice_number': 'CH-204',
                'total_quantity': '3',
                'total_price': '0',
            },
            format='json',
        )
        self.assertEqual(inb.status_code, status.HTTP_200_OK, inb.data)
        self.assertEqual(Decimal(str(inb.data['pos_item']['stock_quantity'])), Decimal('8.000'))

        # POS sale triggers consignment split cleanly (₹400 x 2 = ₹800, 10% comm = ₹80, payout = ₹720)
        sale = self.client.post(
            '/api/orders/pos_checkout/',
            {
                'store_id': self.store.id,
                'payment_method': 'CASH',
                'items': [{'product_id': f'pos_{pos_id}', 'quantity': 2}],
            },
            format='json',
        )
        self.assertEqual(sale.status_code, status.HTTP_201_CREATED, sale.data)
        oi = OrderItem.objects.get(order_id=sale.data['id'], pos_item_id=pos_id)
        self.assertEqual(oi.vendor_id, consign_vendor.id)
        self.assertEqual(oi.commission_amount, Decimal('80.00'))
        self.assertEqual(oi.vendor_payout, Decimal('720.00'))

        # Vendor products list includes this POS item
        v_prods = self.client.get(f'/api/admin/vendors/{consign_vendor.id}/products/?store_id={self.store.id}')
        self.assertEqual(v_prods.status_code, status.HTTP_200_OK)
        self.assertTrue(any(p['product_id'] == f'pos_{pos_id}' for p in v_prods.data.get('products', [])))

        # Customer return of POS item restocks PosItem cleanly
        ret_res = self.client.post(
            '/api/orders/customer_returns/process/',
            {
                'order_id': sale.data['id'],
                'item_id': oi.id,
                'action': 'RETURN',
                'condition': 'GOOD',
                'quantity': 1,
            },
            format='json',
        )
        self.assertEqual(ret_res.status_code, status.HTTP_200_OK, ret_res.data)
        self.assertEqual(PosItem.objects.get(pk=pos_id).stock_quantity, Decimal('7.000'))

    def test_loose_pos_item_auto_formats_name_barcode_and_keywords(self):
        self.client.force_authenticate(user=self.manager)
        res = self.client.post(
            '/api/pos/items/quick_create/',
            {
                'store_id': self.store.id,
                'name': 'Basmati Rice',
                'selling_price': '110.00',
                'unit': 'kg',
                'is_loose_item': True,
                'auto_format_name': True,
            },
            format='json',
        )
        self.assertEqual(res.status_code, status.HTTP_201_CREATED, res.data)
        pos_data = res.data['pos_item']
        self.assertEqual(pos_data['name'], 'Basmati Rice (Loose / kg)')
        self.assertTrue(pos_data['barcode'].startswith('21'))
        self.assertEqual(len(pos_data['barcode']), 13)
        self.assertTrue(pos_data['is_loose_item'])
        self.assertIn('chawal', pos_data['search_keywords'])
        self.assertIn('loose', pos_data['search_keywords'])

        online_sku = Product.objects.create(
            category=self.cat,
            name='Packaged Oil 1L',
            barcode='8909998882221',
            sku='PKG-OIL-1L',
            mrp=Decimal('160.00'),
            net_quantity=Decimal('1.00'),
            unit='L',
            is_loose_item=False,
        )
        sku_loose_res = self.client.post(
            f'/api/admin/products/{online_sku.id}/generate_loose_variants/',
            {'base_1kg_mrp': 100},
            format='json',
        )
        self.assertEqual(sku_loose_res.status_code, status.HTTP_400_BAD_REQUEST)

    def test_rbac_pos_item_delete_and_manager_rider_isolation(self):
        from delivery.models import RiderProfile
        cashier = User.objects.create_user(
            phone='9888000099',
            email='cashier_rbac@exidash.test',
            password='pass1234',
            role='CASHIER',
            name='Counter Cashier',
            is_staff=True,
            store=self.store,
        )
        item = PosItem.objects.create(
            store=self.store,
            name='RBAC Test Biscuits',
            selling_price=Decimal('20.00'),
        )
        self.client.force_authenticate(user=cashier)
        del_forbidden = self.client.delete(f'/api/pos/items/{item.id}/')
        self.assertEqual(del_forbidden.status_code, status.HTTP_403_FORBIDDEN)

        other_store = Store.objects.create(
            name='Branch 2',
            address='22 Second Street',
            short_code='BR2',
            store_type='RETAIL_STORE',
            is_active=True,
        )
        rider_a_user = User.objects.create_user(
            phone='9888000081', email='ra@exidash.test', password='p', role='RIDER', store=self.store
        )
        rider_b_user = User.objects.create_user(
            phone='9888000082', email='rb@exidash.test', password='p', role='RIDER', store=other_store
        )
        rp_a = RiderProfile.objects.create(user=rider_a_user)
        rp_b = RiderProfile.objects.create(user=rider_b_user)

        self.client.force_authenticate(user=self.manager)
        riders_res = self.client.get('/api/delivery/riders/')
        self.assertEqual(riders_res.status_code, status.HTTP_200_OK)
        rows = riders_res.data if isinstance(riders_res.data, list) else riders_res.data.get('results', [])
        rider_ids = {r['id'] for r in rows}
        self.assertIn(rp_a.id, rider_ids)
        self.assertNotIn(rp_b.id, rider_ids)

        del_ok = self.client.delete(f'/api/pos/items/{item.id}/')
        self.assertEqual(del_ok.status_code, status.HTTP_204_NO_CONTENT)

    def test_dark_store_online_only_vs_super_store_pos_only_separation(self):
        # Store.save normalizes legacy RETAIL_STORE -> SUPER_STORE
        self.store.refresh_from_db()
        self.assertEqual(self.store.store_type, 'SUPER_STORE')

        # 0. With only SUPER_STORE active, online storefront home-feed & default-location are empty
        self.client.force_authenticate(user=self.customer)
        empty_feed = self.client.get('/api/catalog/products/home-feed/')
        self.assertEqual(empty_feed.status_code, status.HTTP_200_OK)
        self.assertFalse(empty_feed.data.get('has_store', True))
        self.assertEqual(empty_feed.data['categories'], [])
        self.assertEqual(empty_feed.data['recommended'], [])

        dark_store = Store.objects.create(
            name='Online Dark Hub',
            address='55 Cloud Warehouse',
            short_code='DRK1',
            store_type='DARK_STORE',
            latitude=Decimal('22.572600'),
            longitude=Decimal('88.363900'),
            delivery_radius_km=Decimal('10.00'),
            delivery_status='OPEN',
            is_active=True,
        )
        dark_mgr = User.objects.create_user(
            phone='9888000077', email='dmgr@exidash.test', password='p', role='MANAGER', is_staff=True, store=dark_store
        )

        # 1. Default location & geofence only return DARK_STORE (never SUPER_STORE)
        self.assertTrue(hasattr(self.store, 'pos_config'))
        self.assertFalse(hasattr(self.store, 'online_config'))
        self.assertTrue(hasattr(dark_store, 'online_config'))
        self.assertFalse(hasattr(dark_store, 'pos_config'))
        self.client.force_authenticate(user=self.customer)
        loc_res = self.client.get('/api/core/default-location/')
        self.assertEqual(loc_res.status_code, status.HTTP_200_OK)
        self.assertEqual(loc_res.data['store_id'], dark_store.id)

        # Customer browsing Super Store explicitly is ignored/excluded from storefront
        pkg = Product.objects.create(
            category=self.cat,
            name='Super Store Only SKU',
            barcode='8909998887771',
            sku='SS-ONLY-1',
            mrp=Decimal('100.00'),
            net_quantity=Decimal('1.00'),
            unit='pcs',
            is_loose_item=False,
            sku_status='LIVE',
            is_active=True,
        )
        StoreProduct.objects.create(store=self.store, product=pkg, price=Decimal('95.00'), is_active=True)
        cust_super = self.client.get(f'/api/catalog/products/?store_id={self.store.id}')
        self.assertEqual(cust_super.status_code, status.HTTP_200_OK)
        super_ids = {p['id'] for p in cust_super.data.get('results', cust_super.data)}
        self.assertNotIn(pkg.id, super_ids)

        # 2. When a Super Store exists, Dark Store cannot create POS items or run POS checkout
        self.client.force_authenticate(user=dark_mgr)
        pos_blocked = self.client.post(
            '/api/pos/items/quick_create/',
            {'store_id': dark_store.id, 'name': 'Illegal Dark POS Item', 'selling_price': '25.00'},
            format='json',
        )
        self.assertEqual(pos_blocked.status_code, status.HTTP_403_FORBIDDEN)
        checkout_blocked = self.client.post(
            '/api/orders/pos_checkout/',
            {'store_id': dark_store.id, 'payment_method': 'CASH', 'items': [{'product_id': pkg.id, 'quantity': 1}]},
            format='json',
        )
        self.assertEqual(checkout_blocked.status_code, status.HTTP_403_FORBIDDEN)
        unified_blocked = self.client.get(f'/api/pos/catalog/?store_id={dark_store.id}')
        self.assertEqual(unified_blocked.status_code, status.HTTP_403_FORBIDDEN)

        # 3. Online gift evaluation ignores POS_ONLY & loose items while POS allows POS_ONLY
        from orders.models import PromotionalGiftCampaign
        from orders.gift_service import evaluate_promotional_gifts

        pos_only_gift = Product.objects.create(
            category=self.cat,
            name='POS Only Gift Pouch',
            barcode='8909998887779',
            sku='POS-GIFT-1',
            mrp=Decimal('20.00'),
            net_quantity=Decimal('1.00'),
            unit='pcs',
            sku_status='POS_ONLY',
            is_active=True,
        )
        StoreProduct.objects.create(store=dark_store, product=pos_only_gift, price=Decimal('20.00'), is_active=True)
        Inventory.objects.create(store=dark_store, product=pos_only_gift, on_hand=Decimal('5.000'), reserved=Decimal('0.000'))
        PromotionalGiftCampaign.objects.create(
            name='POS Gift Promo',
            channel='BOTH',
            min_order_amount=Decimal('50.00'),
            target_profit_margin_pct=Decimal('0.00'),
            gift_product=pos_only_gift,
            gift_quantity=1,
            is_active=True,
        )
        cart_rows = [{'product_id': pkg.id, 'quantity': Decimal('1'), 'subtotal': Decimal('95.00'), 'cost': Decimal('60.00')}]
        online_gifts = evaluate_promotional_gifts(store=dark_store, channel='ONLINE', cart_items_resolved=cart_rows)
        self.assertEqual(online_gifts['eligible_gifts'], [])
        offline_gifts = evaluate_promotional_gifts(store=dark_store, channel='OFFLINE', cart_items_resolved=cart_rows)
        self.assertEqual(len(offline_gifts['eligible_gifts']), 1)

        # 4. Locking ONLINE accounting period does not block POS-only expenses
        from core.models import MonthlyAccountReconciliation, ExpenseCategory
        period = timezone.localtime(timezone.now()).strftime('%Y-%m')
        MonthlyAccountReconciliation.objects.create(store=self.store, period=period, channel='ONLINE', status='RECONCILED_LOCKED')
        exp_cat, _ = ExpenseCategory.objects.get_or_create(code='MISCELLANEOUS', defaults={'name': 'Misc'})
        self.client.force_authenticate(user=self.manager)
        pos_exp_ok = self.client.post(
            '/api/admin/expenses/',
            {
                'store': self.store.id,
                'channel': 'POS',
                'category': exp_cat.id,
                'title': 'Counter Rolls',
                'amount': '50.00',
                'payment_status': 'PAID',
                'payment_mode': 'CASH_DRAWER',
                'expense_date': timezone.localtime(timezone.now()).date().isoformat(),
                'billing_period': period,
            },
            format='json',
        )
        self.assertEqual(pos_exp_ok.status_code, status.HTTP_201_CREATED)
        online_exp_blocked = self.client.post(
            '/api/admin/expenses/',
            {
                'store': self.store.id,
                'channel': 'ONLINE',
                'category': exp_cat.id,
                'title': 'Delivery Flyer',
                'amount': '50.00',
                'payment_status': 'PAID',
                'payment_mode': 'CASH_DRAWER',
                'expense_date': timezone.localtime(timezone.now()).date().isoformat(),
                'billing_period': period,
            },
            format='json',
        )
        self.assertEqual(online_exp_blocked.status_code, status.HTTP_403_FORBIDDEN)

    def test_empty_online_isolation_and_dark_store_coords_validation(self):
        # 1. Non-staff customers see empty categories, banners, trending searches, and blocked cart/checkout when 0 active DARK_STOREs
        self.client.force_authenticate(user=self.customer)
        cat_res = self.client.get('/api/catalog/categories/')
        self.assertEqual(cat_res.status_code, status.HTTP_200_OK)
        self.assertEqual(cat_res.data, [])

        ban_res = self.client.get('/api/catalog/banners/')
        self.assertEqual(ban_res.status_code, status.HTTP_200_OK)
        self.assertEqual(ban_res.data, [])

        tr_res = self.client.get('/api/catalog/products/trending_searches/')
        self.assertEqual(tr_res.status_code, status.HTTP_200_OK)
        self.assertEqual(tr_res.data, [])

        pkg = Product.objects.create(
            name='Online Tea', category=self.cat, mrp=Decimal('100.00'),
            barcode='8909998887771', sku='SKU-TEA-1',
            sku_status='LIVE', is_active=True,
        )
        add_res = self.client.post('/api/orders/cart/add/', {'product_id': pkg.id, 'quantity': 1}, format='json')
        self.assertEqual(add_res.status_code, status.HTTP_400_BAD_REQUEST)

        prev_res = self.client.post(
            '/api/orders/checkout_preview/',
            {'items': [{'product_id': pkg.id, 'quantity': 1}], 'store_id': self.store.id},
            format='json',
        )
        self.assertEqual(prev_res.status_code, status.HTTP_200_OK)
        self.assertEqual(prev_res.data.get('handling_fee'), 0.0)
        self.assertFalse(prev_res.data.get('is_serviceable', True))

        # 2. Admin creating DARK_STORE without lat/lng gets 400; SUPER_STORE without lat/lng succeeds
        admin = User.objects.create_superuser(phone='9888000099', email='adm_mm@exidash.test', password='p')
        self.client.force_authenticate(user=admin)
        dark_missing = self.client.post(
            '/api/admin/stores/',
            {'name': 'No Coord Dark', 'store_type': 'DARK_STORE', 'address': 'X'},
            format='json',
        )
        self.assertEqual(dark_missing.status_code, status.HTTP_400_BAD_REQUEST)

        super_ok = self.client.post(
            '/api/admin/stores/',
            {'name': 'Counter Super', 'store_type': 'SUPER_STORE', 'address': 'Main Market'},
            format='json',
        )
        self.assertEqual(super_ok.status_code, status.HTTP_201_CREATED, super_ok.data)

        # 3. Even with an active DARK_STORE & Address, online checkout strictly rejects PAY_LATER & STORE_CREDIT
        from users.models import Address
        dark = Store.objects.create(
            name='Online Dark 2', address='Park St', store_type='DARK_STORE',
            latitude=Decimal('22.572600'), longitude=Decimal('88.363900'),
            delivery_radius_km=Decimal('10.00'), delivery_status='OPEN', is_active=True,
        )
        StoreProduct.objects.create(store=dark, product=pkg, price=Decimal('90.00'), is_active=True)
        z = Zone.objects.create(store=dark, name='Zone D', code='D')
        r = Rack.objects.create(zone=z, rack_number=1)
        s = Shelf.objects.create(rack=r, shelf_code='S1', level=1)
        b = Bin.objects.create(shelf=s, bin_number=1)
        Inventory.objects.create(store=dark, product=pkg, bin=b, on_hand=Decimal('10.000'), reserved=Decimal('0.000'))
        addr = Address.objects.create(
            user=self.customer, house_no='12', street='Park St', city='Kolkata',
            pincode='700016', latitude=Decimal('22.572600'), longitude=Decimal('88.363900'),
        )
        self.client.force_authenticate(user=self.customer)
        online_pl = self.client.post(
            '/api/orders/',
            {
                'items': [{'product_id': pkg.id, 'quantity': 1}],
                'payment_method': 'PAY_LATER',
                'address_id': addr.id,
            },
            format='json',
        )
        self.assertEqual(online_pl.status_code, status.HTTP_400_BAD_REQUEST, online_pl.data)
        self.assertIn('in-store POS billing', str(online_pl.data))

    def test_pos_item_return_partial_cancel_receipt_and_shift_transfer_idempotency(self):
        from orders.models import POSShift, ShiftTransaction
        from pos.models import PosItemBatch

        self.client.force_authenticate(user=self.manager)
        pos_item = PosItem.objects.create(
            store=self.store,
            name='POS Besan',
            barcode='2199990001234',
            selling_price=Decimal('60.00'),
            mrp=Decimal('65.00'),
            purchase_cost=Decimal('42.00'),
            stock_quantity=Decimal('10.000'),
            hsn_code='1106',
            gst_rate=Decimal('5.00'),
            is_active=True,
        )
        self.store.gstin = '19ABCDE1234F1Z5'
        self.store.save(update_fields=['gstin'])
        pos_order = Order.objects.create(
            order_id='ED-POS-RET-1',
            invoice_number='INV-POS-RET-1',
            user=self.customer,
            cashier=self.manager,
            store=self.store,
            order_type='OFFLINE',
            status='DELIVERED',
            payment_method='CASH',
            total_amount=Decimal('120.00'),
        )
        oi = OrderItem.objects.create(
            order=pos_order,
            pos_item=pos_item,
            product_name=pos_item.name,
            quantity=2,
            price=Decimal('60.00'),
            cost_price=Decimal('42.00'),
        )

        # Digital receipt GST summary renders cleanly for PosItem-only orders
        rec_res = self.client.get(f'/bill/{pos_order.invoice_number}/')
        self.assertEqual(rec_res.status_code, status.HTTP_200_OK)
        rec_html = rec_res.content.decode('utf-8')
        self.assertIn('1106', rec_html)
        self.assertIn('POS Besan', rec_html)

        # Store return lookup + GOOD restock creates PosItemBatch
        lk_res = self.client.get(f'/api/orders/customer_returns/lookup/?query={pos_order.invoice_number}')
        self.assertEqual(lk_res.status_code, status.HTTP_200_OK, lk_res.data)
        self.assertTrue(lk_res.data['items'][0]['is_eligible'])
        self.assertEqual(lk_res.data['items'][0]['barcode'], '2199990001234')

        ret_res = self.client.post(
            '/api/orders/customer_returns/process/',
            {
                'order_id': pos_order.order_id,
                'item_id': oi.id,
                'action': 'RETURN',
                'condition': 'GOOD',
                'quantity': 1,
            },
            format='json',
        )
        self.assertEqual(ret_res.status_code, status.HTTP_200_OK, ret_res.data)
        pos_item.refresh_from_db()
        self.assertEqual(pos_item.stock_quantity, Decimal('11.000'))
        self.assertTrue(PosItemBatch.objects.filter(pos_item=pos_item).exists())

        # Partial cancel restores PosItem stock too
        pos_order_active = Order.objects.create(
            order_id='ED-POS-PC-1',
            user=self.customer,
            cashier=self.manager,
            store=self.store,
            order_type='OFFLINE',
            status='PACKED',
            payment_method='CASH',
            total_amount=Decimal('60.00'),
        )
        oi_pc = OrderItem.objects.create(
            order=pos_order_active,
            pos_item=pos_item,
            product_name=pos_item.name,
            quantity=1,
            price=Decimal('60.00'),
        )
        pc_res = self.client.post(
            f'/api/admin/orders/{pos_order_active.id}/partial_cancel_item/',
            {'item_id': oi_pc.id},
            format='json',
        )
        self.assertEqual(pc_res.status_code, status.HTTP_200_OK, pc_res.data)
        pos_item.refresh_from_db()
        self.assertEqual(pos_item.stock_quantity, Decimal('12.000'))

        # sync_transfer_to_shift idempotency across PATCH updates
        shift = POSShift.objects.create(cashier=self.manager, store=self.store, status='OPEN', opening_float=Decimal('500.00'))
        today = timezone.localtime(timezone.now()).date().isoformat()
        tr_res = self.client.post(
            '/api/admin/cash-transfers/',
            {
                'transfer_type': 'SAFE_DROP',
                'channel': 'POS',
                'amount': '200.00',
                'transfer_date': today,
                'notes': 'Evening drop',
            },
            format='json',
        )
        self.assertEqual(tr_res.status_code, status.HTTP_201_CREATED, tr_res.data)
        tr_id = tr_res.data['id']
        self.client.patch(f'/api/admin/cash-transfers/{tr_id}/', {'notes': 'Updated note'}, format='json')
        self.assertEqual(
            ShiftTransaction.objects.filter(shift=shift, reason__contains=f'[TR#{tr_id}]').count(),
            1,
        )


class EnterpriseRbacAndStoreIsolationTests(APITestCase):
    def setUp(self):
        self.super_store = Store.objects.create(
            name='POS Super Store',
            address='Market Road',
            short_code='PSS',
            store_type='SUPER_STORE',
            is_active=True,
        )
        self.dark_store = Store.objects.create(
            name='Online Dark Store',
            address='Tech Park',
            short_code='ODS',
            store_type='DARK_STORE',
            is_active=True,
        )
        self.mega_store = Store.objects.create(
            name='Regional Mega Hub',
            address='Highway 1',
            short_code='RMH',
            store_type='MEGA_STORE',
            is_active=True,
        )
        self.admin = User.objects.create_user(
            phone='9777000001', email='admin_rbac@exidash.test', password='p',
            role='ADMIN', is_staff=True, store=self.super_store
        )
        self.cashier = User.objects.create_user(
            phone='9777000002', email='csh_rbac@exidash.test', password='p', role='CASHIER', is_staff=True, store=self.super_store
        )
        self.picker = User.objects.create_user(
            phone='9777000003', email='pck_rbac@exidash.test', password='p', role='PICKER_PACKER', is_staff=True, store=self.dark_store
        )
        self.inv_mgr = User.objects.create_user(
            phone='9777000004', email='inv_rbac@exidash.test', password='p', role='INVENTORY_MANAGER', is_staff=True, store=self.dark_store
        )
        self.accountant = User.objects.create_user(
            phone='9777000005', email='acc_rbac@exidash.test', password='p',
            role='ACCOUNTANT', is_staff=True, store=self.super_store
        )
        self.catalog_mgr = User.objects.create_user(
            phone='9777000006', email='cat_rbac@exidash.test', password='p',
            role='CATALOG_MANAGER', is_staff=True, store=self.super_store
        )
        self.supervisor = User.objects.create_user(
            phone='9777000007', email='sup_rbac@exidash.test', password='p', role='STORE_SUPERVISOR', is_staff=True, store=self.super_store
        )

    def test_store_type_role_compatibility_on_user_creation(self):
        self.client.force_authenticate(self.admin)

        bad_cashier = self.client.post(
            '/api/admin/users/',
            {'phone': '9777100001', 'role': 'CASHIER', 'store': self.dark_store.id, 'password': 'p'},
            format='json',
        )
        self.assertEqual(bad_cashier.status_code, status.HTTP_400_BAD_REQUEST)

        bad_picker = self.client.post(
            '/api/admin/users/',
            {'phone': '9777100002', 'role': 'PICKER_PACKER', 'store': self.super_store.id, 'password': 'p'},
            format='json',
        )
        self.assertEqual(bad_picker.status_code, status.HTTP_400_BAD_REQUEST)

        bad_rider = self.client.post(
            '/api/admin/users/',
            {'phone': '9777100003', 'role': 'RIDER', 'store': self.super_store.id},
            format='json',
        )
        self.assertEqual(bad_rider.status_code, status.HTTP_400_BAD_REQUEST)

        good_cashier = self.client.post(
            '/api/admin/users/',
            {'phone': '9777100004', 'role': 'CASHIER', 'store': self.super_store.id, 'password': 'p'},
            format='json',
        )
        self.assertEqual(good_cashier.status_code, status.HTTP_201_CREATED, good_cashier.data)
        self.assertTrue(good_cashier.data['user_code'].startswith('ED-CSH-'))

        good_acc = self.client.post(
            '/api/admin/users/',
            {
                'phone': '9777100005',
                'role': 'ACCOUNTANT',
                'email': 'acc2@exidash.test',
                'password': 'p',
                'store': self.super_store.id,
            },
            format='json',
        )
        self.assertEqual(good_acc.status_code, status.HTTP_201_CREATED, good_acc.data)
        self.assertTrue(good_acc.data['user_code'].startswith('ED-ACC-'))

    def test_store_app_otp_blocks_web_only_roles_and_allows_floor_roles(self):
        with self.settings(DEBUG=True):
            res_acc = self.client.post(
                '/api/auth/verify/',
                {'phone': self.accountant.phone, 'otp': '1234', 'app_type': 'STORE'},
                format='json',
            )
            self.assertEqual(res_acc.status_code, status.HTTP_403_FORBIDDEN)

            res_cat = self.client.post(
                '/api/auth/login/',
                {'phone': self.catalog_mgr.phone, 'app_type': 'STORE'},
                format='json',
            )
            self.assertEqual(res_cat.status_code, status.HTTP_403_FORBIDDEN)

            res_pck = self.client.post(
                '/api/auth/verify/',
                {'phone': self.picker.phone, 'otp': '1234', 'app_type': 'STORE'},
                format='json',
            )
            self.assertEqual(res_pck.status_code, status.HTTP_200_OK, res_pck.data)
            self.assertEqual(res_pck.data['user']['role'], 'PICKER_PACKER')

    def test_endpoint_rbac_isolation_across_professional_roles(self):
        # 1. Cashier on Super Store: POS allowed, Dark Store picks & Accounting & FMCG edits blocked
        self.client.force_authenticate(self.cashier)
        self.assertEqual(self.client.get(f'/api/pos/items/?store_id={self.super_store.id}').status_code, status.HTTP_200_OK)
        self.assertEqual(self.client.get('/api/orders/picktasks/').status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(self.client.get('/api/admin/expenses/').status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(self.client.get('/api/admin/monthly-reconciliations/').status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(
            self.client.post('/api/admin/fmcg-master/', {'gtin': '8901234567890', 'name': 'Test'}, format='json').status_code,
            status.HTTP_403_FORBIDDEN,
        )

        # 2. Picker & Packer on Dark Store: Picks & Inventory read allowed, POS & Expenses blocked
        self.client.force_authenticate(self.picker)
        self.assertEqual(self.client.get(f'/api/orders/picktasks/?store_id={self.dark_store.id}').status_code, status.HTTP_200_OK)
        self.assertEqual(self.client.get(f'/api/inventory/inventory/?store_id={self.dark_store.id}').status_code, status.HTTP_200_OK)
        self.assertEqual(
            self.client.post('/api/pos/items/', {'name': 'Blocked POS Item', 'selling_price': '10'}, format='json').status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(self.client.get('/api/admin/expenses/').status_code, status.HTTP_403_FORBIDDEN)

        # 3. Inventory Manager: PO & Bins allowed, Expenses & POS Scan blocked
        self.client.force_authenticate(self.inv_mgr)
        self.assertEqual(self.client.get(f'/api/inventory/procurement/po/?store_id={self.dark_store.id}').status_code, status.HTTP_200_OK)
        self.assertEqual(self.client.get(f'/api/admin/locations/?store_id={self.dark_store.id}').status_code, status.HTTP_200_OK)
        self.assertEqual(self.client.get('/api/admin/expenses/').status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(self.client.post('/api/orders/pos_remote_scan/', {'barcode': '12345'}, format='json').status_code, status.HTTP_403_FORBIDDEN)

        # 4. Accountant: Reconciliation, Expenses, Analytics, Cashier Shift GET allowed; Month lock, Picks, Users POST blocked
        self.client.force_authenticate(self.accountant)
        self.assertEqual(self.client.get('/api/admin/monthly-reconciliations/').status_code, status.HTTP_200_OK)
        self.assertEqual(self.client.get('/api/admin/expenses/').status_code, status.HTTP_200_OK)
        self.assertEqual(self.client.get('/api/admin/pos-shifts/').status_code, status.HTTP_200_OK)
        self.assertEqual(self.client.get('/api/admin/dashboard/').status_code, status.HTTP_200_OK)
        recon = MonthlyAccountReconciliation.objects.create(store=self.super_store, period='2026-12', status='DRAFT')
        self.assertEqual(self.client.post(f'/api/admin/monthly-reconciliations/{recon.id}/lock_month/').status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(self.client.get('/api/orders/picktasks/').status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(
            self.client.post('/api/admin/users/', {'phone': '9777200001', 'role': 'CASHIER'}, format='json').status_code,
            status.HTTP_403_FORBIDDEN,
        )

        # 5. Catalog Manager: Category creation & FMCG read allowed; Expenses & Picks & Reconciliation blocked
        self.client.force_authenticate(self.catalog_mgr)
        self.assertEqual(self.client.get('/api/admin/fmcg-master/').status_code, status.HTTP_200_OK)
        cat_res = self.client.post('/api/admin/categories/', {'name': 'RBAC Test Dairy'}, format='json')
        self.assertEqual(cat_res.status_code, status.HTTP_201_CREATED, cat_res.data)
        self.assertEqual(self.client.get('/api/admin/expenses/').status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(self.client.get('/api/orders/picktasks/').status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(self.client.get('/api/admin/monthly-reconciliations/').status_code, status.HTTP_403_FORBIDDEN)

        # 6. Store Supervisor: Orders & POS Shifts allowed; Month reconciliation blocked
        self.client.force_authenticate(self.supervisor)
        self.assertEqual(self.client.get(f'/api/admin/orders/?store_id={self.super_store.id}').status_code, status.HTTP_200_OK)
        self.assertEqual(self.client.get(f'/api/admin/pos-shifts/?store_id={self.super_store.id}').status_code, status.HTTP_200_OK)
        self.assertEqual(self.client.get('/api/admin/monthly-reconciliations/').status_code, status.HTTP_403_FORBIDDEN)


class AccountingSeparationRegressionTests(APITestCase):
    def setUp(self):
        self.super_store = Store.objects.create(
            name='Super POS Store', address='Main Rd', short_code='SPS', store_type='SUPER_STORE', is_active=True
        )
        self.dark_store = Store.objects.create(
            name='Online Dark Store', address='Hub Rd', short_code='ODS2', store_type='DARK_STORE', is_active=True
        )
        self.admin = User.objects.create_user(
            phone='9666000001', email='admin_acc@exidash.test', password='p',
            role='ADMIN', is_staff=True, store=self.super_store
        )
        self.accountant = User.objects.create_user(
            phone='9666000002', email='acc_sep@exidash.test', password='p',
            role='ACCOUNTANT', is_staff=True, store=self.super_store
        )
        self.customer = User.objects.create_user(
            phone='9666000003', email='cust_sep@exidash.test', password='p', role='CUSTOMER'
        )
        self.cat, _ = ExpenseCategory.objects.get_or_create(code='MISCELLANEOUS', defaults={'name': 'Misc'})

    def test_reconciliation_direct_crud_lock_bypass_blocked(self):
        recon = MonthlyAccountReconciliation.objects.create(
            store=self.super_store, period='2026-12', channel='POS', status='RECONCILED_LOCKED'
        )
        self.client.force_authenticate(self.accountant)
        self.assertEqual(
            self.client.patch(f'/api/admin/monthly-reconciliations/{recon.id}/', {'status': 'DRAFT_OPEN'}, format='json').status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.delete(f'/api/admin/monthly-reconciliations/{recon.id}/').status_code,
            status.HTTP_403_FORBIDDEN,
        )
        recon.refresh_from_db()
        self.assertEqual(recon.status, 'RECONCILED_LOCKED')

    def test_online_expense_and_transfer_never_sync_into_pos_shift(self):
        from orders.models import POSShift, ShiftTransaction
        from core.accounting_services.shifts import sync_store_expense_to_shift, sync_transfer_to_shift

        shift = POSShift.objects.create(store=self.super_store, cashier=self.admin, status='OPEN', opening_float=Decimal('1000.00'))
        today = timezone.localtime(timezone.now()).date()
        exp = StoreExpense.objects.create(
            store=self.super_store,
            channel='ONLINE',
            category=self.cat,
            title='Online Ad Cash',
            amount=Decimal('250.00'),
            paid_amount=Decimal('250.00'),
            billing_period=today.strftime('%Y-%m'),
            expense_date=today,
            paid_date=today,
            payment_status='PAID',
            payment_mode='CASH_DRAWER',
        )
        tr = CashBankTransfer.objects.create(
            store=self.super_store,
            channel='ONLINE',
            transfer_type='OWNER_DRAWING',
            purpose_category='OWNER_PERSONAL_DRAWING',
            account_mode='CASH_DRAWER',
            amount=Decimal('300.00'),
            transfer_date=today,
        )
        self.assertIsNone(sync_store_expense_to_shift(exp, user=self.admin))
        self.assertIsNone(sync_transfer_to_shift(tr, user=self.admin))
        self.assertEqual(ShiftTransaction.objects.filter(shift=shift).count(), 0)

    def test_exact_channel_split_zero_pct_and_shared_transfer_allocation(self):
        from core.accounting_services.passbook import allocate_amount_for_channel, summarize_transfers

        today = timezone.localtime(timezone.now()).date()
        # Explicit 0% online split must allocate 0 to ONLINE and 100% to POS (no falsy-zero 50/50 bug!)
        exp_zero = StoreExpense(channel='SHARED', online_split_pct=Decimal('0.00'), amount=Decimal('100.00'))
        self.assertEqual(allocate_amount_for_channel(Decimal('100.00'), exp_zero, 'ONLINE'), Decimal('0.00'))
        self.assertEqual(allocate_amount_for_channel(Decimal('100.00'), exp_zero, 'POS'), Decimal('100.00'))

        # Odd paise 50/50 split must sum exactly to CONSOLIDATED (100.01)
        exp_odd = StoreExpense(channel='SHARED', online_split_pct=Decimal('50.00'), amount=Decimal('100.01'))
        on_part = allocate_amount_for_channel(Decimal('100.01'), exp_odd, 'ONLINE')
        pos_part = allocate_amount_for_channel(Decimal('100.01'), exp_odd, 'POS')
        self.assertEqual(on_part + pos_part, Decimal('100.01'))

        # SHARED CashBankTransfer must appear in ONLINE + POS summing exactly to CONSOLIDATED
        CashBankTransfer.objects.create(
            store=self.super_store,
            channel='SHARED',
            transfer_type='OWNER_DRAWING',
            purpose_category='OWNER_PERSONAL_DRAWING',
            account_mode='CASH_DRAWER',
            amount=Decimal('100.01'),
            transfer_date=today,
        )
        t_on = summarize_transfers(self.super_store, today, today, channel='ONLINE')['owner_drawings_cash']
        t_pos = summarize_transfers(self.super_store, today, today, channel='POS')['owner_drawings_cash']
        t_all = summarize_transfers(self.super_store, today, today, channel='CONSOLIDATED')['owner_drawings_cash']
        self.assertEqual(t_on + t_pos, t_all)
        self.assertEqual(t_all, Decimal('100.01'))

    def test_pos_shift_excludes_online_cod_order_payments(self):
        from orders.models import OrderPayment, POSShift
        from orders.serializers.shifts import POSShiftSerializer

        shift = POSShift.objects.create(store=self.dark_store, status='OPEN', opening_float=Decimal('500.00'))
        online_ord = Order.objects.create(
            order_id='ED-ONL-COD-1',
            user=self.customer,
            store=self.dark_store,
            order_type='ONLINE',
            status='DELIVERED',
            payment_method='COD',
            total_amount=Decimal('400.00'),
        )
        OrderPayment.objects.create(order=online_ord, payment_method='CASH', amount=Decimal('400.00'))
        metrics = POSShiftSerializer(shift).get_live_metrics(shift)
        self.assertEqual(Decimal(str(metrics['cash_sales'])), Decimal('0.00'))

    def test_recurring_expense_preserves_channel_and_accountant_access(self):
        from core.models import RecurringExpenseProfile

        self.client.force_authenticate(self.accountant)
        # Accountant can read Pay Later customer directory without 403
        self.assertEqual(self.client.get('/api/orders/pos_customers/').status_code, status.HTTP_200_OK)

        # StoreExpense validates online_split_pct <= 100
        bad_exp = self.client.post(
            '/api/admin/expenses/',
            {
                'store': self.super_store.id,
                'category': self.cat.id,
                'title': 'Bad Split',
                'amount': '100.00',
                'channel': 'SHARED',
                'online_split_pct': '150.00',
                'expense_date': timezone.localtime(timezone.now()).date().isoformat(),
            },
            format='json',
        )
        self.assertEqual(bad_exp.status_code, status.HTTP_400_BAD_REQUEST)

        # Recurring expense generator preserves channel & online_split_pct
        RecurringExpenseProfile.objects.create(
            store=self.dark_store,
            channel='ONLINE',
            online_split_pct=Decimal('100.00'),
            category=self.cat,
            title='Cloud Hosting',
            default_amount=Decimal('999.00'),
        )
        gen_res = self.client.post(
            '/api/admin/recurring-expenses/generate_monthly_expenses/',
            {'store_id': self.dark_store.id, 'billing_period': '2026-11'},
            format='json',
        )
        self.assertEqual(gen_res.status_code, status.HTTP_200_OK, gen_res.data)
        created = StoreExpense.objects.get(store=self.dark_store, title='Cloud Hosting', billing_period='2026-11')
        self.assertEqual(created.channel, 'ONLINE')
        self.assertEqual(created.online_split_pct, Decimal('100.00'))

        # Accountant can call vendor settle (returns 400 when no unsettled items, NOT 403!)
        v = Vendor.objects.create(name='Test Consign', phone='9666999999', vendor_type='CONSIGNMENT_PARTNER')
        settle_res = self.client.post(f'/api/admin/vendors/{v.id}/settle/', {}, format='json')
        self.assertNotEqual(settle_res.status_code, status.HTTP_403_FORBIDDEN)

    def test_per_item_discount_enforces_purchase_cost_floor(self):
        self.client.force_authenticate(self.admin)
        item_ok = PosItem.objects.create(
            store=self.super_store,
            name='Discountable Item',
            barcode='2199880001111',
            mrp=Decimal('120.00'),
            selling_price=Decimal('100.00'),
            purchase_cost=Decimal('80.00'),
            stock_quantity=Decimal('10.000'),
            is_active=True,
        )
        # Discount below purchase cost (100 - 25 = 75 < 80) must be rejected
        bad_res = self.client.post(
            '/api/orders/pos_checkout/',
            {
                'store_id': self.super_store.id,
                'payment_method': 'CASH',
                'items': [{'pos_item_id': item_ok.id, 'quantity': 2, 'unit_discount': '25.00'}],
            },
            format='json',
        )
        self.assertEqual(bad_res.status_code, status.HTTP_400_BAD_REQUEST)

        # Valid discount within cost floor (100 - 15 = 85 >= 80) succeeds with discounted total
        good_res = self.client.post(
            '/api/orders/pos_checkout/',
            {
                'store_id': self.super_store.id,
                'payment_method': 'CASH',
                'items': [{'pos_item_id': item_ok.id, 'quantity': 2, 'unit_discount': '15.00'}],
            },
            format='json',
        )
        self.assertEqual(good_res.status_code, status.HTTP_201_CREATED, good_res.data)
        self.assertEqual(Decimal(str(good_res.data['total_amount'])), Decimal('170.00'))

        # Inventory price already below purchase cost: extra discount blocked, normal billing allowed
        item_loss = PosItem.objects.create(
            store=self.super_store,
            name='At Cost Item',
            barcode='2199880002222',
            mrp=Decimal('100.00'),
            selling_price=Decimal('75.00'),
            purchase_cost=Decimal('80.00'),
            stock_quantity=Decimal('5.000'),
            is_active=True,
        )
        disc_blocked = self.client.post(
            '/api/orders/pos_checkout/',
            {
                'store_id': self.super_store.id,
                'payment_method': 'CASH',
                'items': [{'pos_item_id': item_loss.id, 'quantity': 1, 'unit_discount': '5.00'}],
            },
            format='json',
        )
        self.assertEqual(disc_blocked.status_code, status.HTTP_400_BAD_REQUEST)

        no_disc_ok = self.client.post(
            '/api/orders/pos_checkout/',
            {
                'store_id': self.super_store.id,
                'payment_method': 'CASH',
                'items': [{'pos_item_id': item_loss.id, 'quantity': 1, 'unit_discount': '0.00'}],
            },
            format='json',
        )
        self.assertEqual(no_disc_ok.status_code, status.HTTP_201_CREATED, no_disc_ok.data)
        self.assertEqual(Decimal(str(no_disc_ok.data['total_amount'])), Decimal('75.00'))



