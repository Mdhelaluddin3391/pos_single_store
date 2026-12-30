from datetime import date, timedelta
from decimal import Decimal
from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APITestCase

from catalog.models import Product, StoreProduct
from inventory.models import Inventory, InventoryBatch
from orders.models import OrderItem
from users.models import Address
from warehouse.models import Store

User = get_user_model()


class QuickPosOnlyOnboardTests(APITestCase):
    def setUp(self):
        self.store = Store.objects.create(
            name='Counter Store',
            address='44 Counter Lane',
            short_code='CTS',
            latitude=Decimal('22.572600'),
            longitude=Decimal('88.363900'),
            delivery_radius_km=Decimal('10.00'),
            delivery_status='OPEN',
            is_active=True,
        )
        self.cashier = User.objects.create_user(
            phone='9777000001',
            email='cashier_qp@exidash.test',
            password='pass1234',
            role='CASHIER',
            name='POS Cashier',
            is_staff=True,
            store=self.store,
        )
        self.customer = User.objects.create_user(
            phone='9777000002',
            email='cust_qp@exidash.test',
            password='pass1234',
            role='CUSTOMER',
            name='Online Customer',
        )
        self.address = Address.objects.create(
            user=self.customer,
            type='HOME',
            name='Online Customer',
            phone='9777000002',
            house_no='2B',
            street='Park Street',
            city='Kolkata',
            pincode='700016',
            latitude=Decimal('22.572600'),
            longitude=Decimal('88.363900'),
            nearest_store=self.store,
            is_default=True,
        )

    def test_quick_pos_onboard_online_isolation_keyword_search_and_checkout(self):
        self.client.force_authenticate(user=self.cashier)
        exp_date = (date.today() + timedelta(days=120)).isoformat()

        res = self.client.post(
            '/api/inventory/inventory/quick_pos_onboard/',
            {
                'store_id': self.store.id,
                'name': 'Local Organic Jaggery',
                'barcode': '8901234998877',
                'purchase_price': '40.00',
                'selling_price': '60.00',
                'quantity': '10',
                'expiry_date': exp_date,
                'gst_rate': '5',
                'unit': 'pack',
                'search_keywords': 'gur, meetha, sugarcane',
            },
            format='json',
        )
        self.assertEqual(res.status_code, status.HTTP_201_CREATED, res.data)
        self.assertTrue(res.data['created'])
        prod_id = res.data['product']['id']

        prod = Product.objects.get(pk=prod_id)
        self.assertEqual(prod.sku_status, 'POS_ONLY')
        self.assertEqual(prod.search_keywords, 'gur, meetha, sugarcane')
        batch = InventoryBatch.objects.get(product=prod)
        self.assertEqual(batch.purchase_price, Decimal('40.00'))
        self.assertEqual(str(batch.expiry_date), exp_date)

        # Online Customer MUST NOT see POS_ONLY items in suggestions, barcode lookup, or online checkout
        self.client.force_authenticate(user=self.customer)
        cust_sugg = self.client.get(f'/api/catalog/products/suggestions/?q=gur&store_id={self.store.id}&for_pos=1')
        self.assertEqual(cust_sugg.status_code, status.HTTP_200_OK)
        self.assertEqual(cust_sugg.data['suggestions'], [])

        cust_bc = self.client.get(f'/api/catalog/products/by_barcode/?barcode=8901234998877&store_id={self.store.id}')
        self.assertEqual(cust_bc.status_code, status.HTTP_404_NOT_FOUND)

        cust_ord = self.client.post(
            '/api/orders/',
            {
                'items': [{'product_id': prod.id, 'quantity': 1}],
                'address_id': self.address.id,
                'payment_method': 'COD',
            },
            format='json',
        )
        self.assertEqual(cust_ord.status_code, status.HTTP_400_BAD_REQUEST)

        # Staff POS MUST find POS_ONLY item by search_keywords, in pos_catalog, and bill it with exact purchase cost
        self.client.force_authenticate(user=self.cashier)
        pos_sugg = self.client.get(f'/api/catalog/products/suggestions/?q=gur&store_id={self.store.id}&for_pos=1')
        self.assertEqual(pos_sugg.status_code, status.HTTP_200_OK)
        self.assertTrue(any(s['id'] == prod.id for s in pos_sugg.data['suggestions']))

        pos_cat = self.client.get(f'/api/catalog/products/pos_catalog/?store_id={self.store.id}')
        self.assertEqual(pos_cat.status_code, status.HTTP_200_OK)
        cat_match = next(p for p in pos_cat.data['products'] if p['id'] == prod.id)
        self.assertEqual(cat_match['search_keywords'], 'gur, meetha, sugarcane')
        self.assertEqual(cat_match['sku_status'], 'POS_ONLY')

        pos_bill = self.client.post(
            '/api/orders/pos_checkout/',
            {
                'store_id': self.store.id,
                'payment_method': 'CASH',
                'items': [{'product_id': prod.id, 'quantity': 2}],
            },
            format='json',
        )
        self.assertEqual(pos_bill.status_code, status.HTTP_201_CREATED, pos_bill.data)
        oi = OrderItem.objects.get(order_id=pos_bill.data['id'], product=prod)
        self.assertEqual(oi.price, Decimal('60.00'))
        self.assertEqual(oi.cost_price, Decimal('40.00'))
        inv = Inventory.objects.get(store=self.store, product=prod)
        self.assertEqual(inv.on_hand, Decimal('8.000'))

        # Restock & merge search keywords with allow_existing=True
        restock = self.client.post(
            '/api/inventory/inventory/quick_pos_onboard/',
            {
                'store_id': self.store.id,
                'barcode': '8901234998877',
                'purchase_price': '42.00',
                'selling_price': '65.00',
                'quantity': '5',
                'search_keywords': 'jaggery, gur',
                'allow_existing': True,
            },
            format='json',
        )
        self.assertEqual(restock.status_code, status.HTTP_200_OK, restock.data)
        prod.refresh_from_db()
        self.assertIn('jaggery', prod.search_keywords)
        self.assertEqual(StoreProduct.objects.get(store=self.store, product=prod).price, Decimal('65.00'))

    def test_quick_pos_auto_generates_barcode_when_blank(self):
        self.client.force_authenticate(user=self.cashier)
        res = self.client.post(
            '/api/inventory/inventory/quick_pos_onboard/',
            {
                'store_id': self.store.id,
                'name': 'Loose Fresh Ginger',
                'purchase_price': '80.00',
                'selling_price': '120.00',
                'quantity': '3',
                'unit': 'kg',
                'search_keywords': 'adrak, ginger',
            },
            format='json',
        )
        self.assertEqual(res.status_code, status.HTTP_201_CREATED, res.data)
        bc = res.data['product']['barcode']
        self.assertTrue(bc.startswith('20') and len(bc) == 13)

    def test_register_first_then_inbound_with_expiry(self):
        self.client.force_authenticate(user=self.cashier)
        reg = self.client.post(
            '/api/inventory/inventory/quick_pos_onboard/',
            {
                'store_id': self.store.id,
                'name': 'Local Papaya Jam 200g',
                'barcode': '8909998887771',
                'purchase_price': '0.00',
                'selling_price': '45.00',
                'quantity': 0,
                'search_keywords': 'jam, papaya',
            },
            format='json',
        )
        self.assertEqual(reg.status_code, status.HTTP_201_CREATED, reg.data)
        self.assertEqual(reg.data['barcode'], '8909998887771')
        pid = reg.data['product']['id']

        lookup = self.client.get(f'/api/catalog/products/by_barcode/?barcode=8909998887771&store_id={self.store.id}')
        self.assertEqual(lookup.status_code, status.HTTP_200_OK)
        self.assertEqual(lookup.data['id'], pid)
        self.assertEqual(float(lookup.data['available_stock']), 0.0)

        from warehouse.models import Zone, Rack, Shelf, Bin
        zone = Zone.objects.create(store=self.store, name='Main', code='A')
        rack = Rack.objects.create(zone=zone, rack_number=1)
        shelf = Shelf.objects.create(rack=rack, shelf_code='S1', level=1)
        bin_obj = Bin.objects.create(shelf=shelf, bin_number=1)

        exp = (date.today() + timedelta(days=120)).isoformat()
        inb = self.client.post(
            '/api/inventory/inventory/inbound/',
            {
                'store_id': self.store.id,
                'product_id': pid,
                'total_quantity': '10',
                'damaged_quantity': '0',
                'total_price': '320.00',
                'mrp': '45.00',
                'expiry_date': exp,
                'bin_location': bin_obj.barcode,
            },
            format='json',
        )
        self.assertEqual(inb.status_code, status.HTTP_200_OK, inb.data)
        self.assertEqual(float(inb.data['per_piece_price']), 32.0)

        after = self.client.get(f'/api/catalog/products/by_barcode/?barcode=8909998887771&store_id={self.store.id}')
        self.assertEqual(after.status_code, status.HTTP_200_OK)
        self.assertEqual(float(after.data['available_stock']), 10.0)
        self.assertEqual(float(after.data['cost_price']), 32.0)
