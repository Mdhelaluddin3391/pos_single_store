from decimal import Decimal
from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APITestCase

from catalog.models import Category, Product, StoreProduct
from inventory.models import Inventory, InventoryBatch
from inventory.services import get_available_stock
from orders.models import Order, OrderItem, PromotionalGiftCampaign
from users.models import Address
from warehouse.models import Bin, Rack, Shelf, Store, Zone

User = get_user_model()


class PromotionalGiftCampaignTests(APITestCase):
    def setUp(self):
        self.store = Store.objects.create(
            name='Gift Test Store',
            address='12 Park Lane',
            short_code='GTS',
            latitude=Decimal('22.572600'),
            longitude=Decimal('88.363900'),
            delivery_radius_km=Decimal('10.00'),
            delivery_status='OPEN',
            is_active=True,
        )
        zone = Zone.objects.create(store=self.store, name='Main', code='A')
        rack = Rack.objects.create(zone=zone, rack_number=1)
        shelf = Shelf.objects.create(rack=rack, shelf_code='S1', level=1)
        self.bin_obj = Bin.objects.create(shelf=shelf, bin_number=1)

        self.admin = User.objects.create_user(
            phone='9888000001',
            email='admin_gift@exidash.test',
            password='pass1234',
            role='ADMIN',
            name='Admin User',
            is_staff=True,
            is_superuser=True,
        )
        self.cashier = User.objects.create_user(
            phone='9888000002',
            email='cashier_gift@exidash.test',
            password='pass1234',
            role='CASHIER',
            name='Cashier User',
            is_staff=True,
            store=self.store,
        )
        self.customer = User.objects.create_user(
            phone='9888000003',
            email='cust_gift@exidash.test',
            password='pass1234',
            role='CUSTOMER',
            name='Customer User',
        )
        self.address = Address.objects.create(
            user=self.customer,
            type='HOME',
            name='Customer User',
            phone='9888000003',
            house_no='10A',
            street='Salt Lake',
            city='Kolkata',
            pincode='700091',
            latitude=Decimal('22.572600'),
            longitude=Decimal('88.363900'),
            nearest_store=self.store,
            is_default=True,
        )

        self.cat = Category.objects.create(name='Gift Test Category')

        # 1. Free Gift Product: MRP 10, Cost 5.00, Stock 10
        self.gift_prod = Product.objects.create(
            category=self.cat,
            name='Promo Chocolate 10g',
            mrp=Decimal('10.00'),
            barcode='8907771110001',
            sku='8907771110001',
            sku_status='LIVE',
            is_active=True,
        )
        StoreProduct.objects.create(store=self.store, product=self.gift_prod, price=Decimal('10.00'), is_active=True)
        gb = InventoryBatch.objects.create(
            product=self.gift_prod, batch_number='GIFT-B1', purchase_price=Decimal('5.00'), mrp=Decimal('10.00')
        )
        Inventory.objects.create(store=self.store, product=self.gift_prod, bin=self.bin_obj, batch=gb, on_hand=Decimal('10.000'))

        # 2. High-Margin Product: Selling 200, Cost 150 (Profit 50 = 25% margin)
        self.high_margin_prod = Product.objects.create(
            category=self.cat,
            name='High Margin Dry Fruits',
            mrp=Decimal('220.00'),
            barcode='8907771110002',
            sku='8907771110002',
            sku_status='LIVE',
            is_active=True,
        )
        StoreProduct.objects.create(store=self.store, product=self.high_margin_prod, price=Decimal('200.00'), is_active=True)
        hb = InventoryBatch.objects.create(
            product=self.high_margin_prod, batch_number='HM-B1', purchase_price=Decimal('150.00'), mrp=Decimal('220.00')
        )
        Inventory.objects.create(store=self.store, product=self.high_margin_prod, bin=self.bin_obj, batch=hb, on_hand=Decimal('20.000'))

        # 3. Low-Margin Product: Selling 200, Cost 186 (Profit 14 = 7% margin)
        self.low_margin_prod = Product.objects.create(
            category=self.cat,
            name='Low Margin Oil 1L',
            mrp=Decimal('210.00'),
            barcode='8907771110003',
            sku='8907771110003',
            sku_status='LIVE',
            is_active=True,
        )
        StoreProduct.objects.create(store=self.store, product=self.low_margin_prod, price=Decimal('200.00'), is_active=True)
        lb = InventoryBatch.objects.create(
            product=self.low_margin_prod, batch_number='LM-B1', purchase_price=Decimal('186.00'), mrp=Decimal('210.00')
        )
        Inventory.objects.create(store=self.store, product=self.low_margin_prod, bin=self.bin_obj, batch=lb, on_hand=Decimal('20.000'))

    def test_campaign_crud_and_pos_online_margin_floor_guard(self):
        # 1. Admin configures Event Free Gift Campaign with 10% target margin floor
        self.client.force_authenticate(user=self.admin)
        camp_res = self.client.post(
            '/api/admin/gift-campaigns/',
            {
                'name': 'Festival 10% Margin Gift',
                'description': 'Free Chocolate when order preserves >=10% net margin',
                'store': self.store.id,
                'channel': 'BOTH',
                'gift_product': self.gift_prod.id,
                'gift_quantity': 1,
                'min_order_amount': '100.00',
                'target_profit_margin_pct': '10.00',
                'auto_apply': True,
                'priority': 10,
                'is_active': True,
            },
            format='json',
        )
        self.assertEqual(camp_res.status_code, status.HTTP_201_CREATED, camp_res.data)
        camp_id = camp_res.data['id']

        # 2. Low-margin POS cart (Selling 200, Cost 186 -> profit 14; minus 5 gift = 9 = 4.5% < 10% target)
        self.client.force_authenticate(user=self.cashier)
        low_prev = self.client.post(
            '/api/orders/pos_gift_preview/',
            {
                'store_id': self.store.id,
                'items': [{'product_id': self.low_margin_prod.id, 'quantity': 1}],
            },
            format='json',
        )
        self.assertEqual(low_prev.status_code, status.HTTP_200_OK)
        self.assertIsNone(low_prev.data['best_gift'])
        self.assertIsNotNone(low_prev.data['near_miss_gift'])
        self.assertIn('10.0%', low_prev.data['near_miss_gift']['blocked_reason'])

        # Auto POS checkout on low-margin cart completes WITHOUT giving free gift
        low_checkout = self.client.post(
            '/api/orders/pos_checkout/',
            {
                'store_id': self.store.id,
                'payment_method': 'CASH',
                'items': [{'product_id': self.low_margin_prod.id, 'quantity': 1}],
            },
            format='json',
        )
        self.assertEqual(low_checkout.status_code, status.HTTP_201_CREATED, low_checkout.data)
        self.assertIsNone(low_checkout.data.get('gift_campaign'))
        self.assertEqual(get_available_stock(self.gift_prod, store=self.store), Decimal('10.000'))

        # Explicit claim on low-margin cart must be rejected (400)
        bad_claim = self.client.post(
            '/api/orders/pos_checkout/',
            {
                'store_id': self.store.id,
                'payment_method': 'CASH',
                'gift_campaign_id': camp_id,
                'items': [{'product_id': self.low_margin_prod.id, 'quantity': 1}],
            },
            format='json',
        )
        self.assertEqual(bad_claim.status_code, status.HTTP_400_BAD_REQUEST)

        # 3. High-margin POS cart (Selling 200, Cost 150 -> profit 50; minus 5 gift = 45 = 22.5% >= 10%)
        high_prev = self.client.post(
            '/api/orders/pos_gift_preview/',
            {
                'store_id': self.store.id,
                'items': [{'product_id': self.high_margin_prod.id, 'quantity': 1}],
            },
            format='json',
        )
        self.assertEqual(high_prev.status_code, status.HTTP_200_OK)
        self.assertIsNotNone(high_prev.data['best_gift'])
        self.assertEqual(high_prev.data['best_gift']['campaign_id'], camp_id)
        self.assertEqual(high_prev.data['best_gift']['projected_margin_pct'], 22.5)

        # If cashier gives a ₹30 custom discount -> remaining profit (50 - 30 - 5 = 15) on ₹170 net = 8.82% < 10%, so blocked!
        disc_prev = self.client.post(
            '/api/orders/pos_gift_preview/',
            {
                'store_id': self.store.id,
                'discount_amount': '30.00',
                'items': [{'product_id': self.high_margin_prod.id, 'quantity': 1}],
            },
            format='json',
        )
        self.assertEqual(disc_prev.status_code, status.HTTP_200_OK)
        self.assertIsNone(disc_prev.data['best_gift'])

        # Complete high-margin POS checkout -> attaches free gift OrderItem at ₹0, cost ₹5
        high_checkout = self.client.post(
            '/api/orders/pos_checkout/',
            {
                'store_id': self.store.id,
                'payment_method': 'CASH',
                'items': [{'product_id': self.high_margin_prod.id, 'quantity': 1}],
            },
            format='json',
        )
        self.assertEqual(high_checkout.status_code, status.HTTP_201_CREATED, high_checkout.data)
        self.assertEqual(high_checkout.data.get('gift_campaign'), camp_id)
        self.assertEqual(Decimal(str(high_checkout.data.get('gift_cost_total'))), Decimal('5.00'))
        self.assertEqual(get_available_stock(self.gift_prod, store=self.store), Decimal('9.000'))

        pos_order = Order.objects.get(id=high_checkout.data['id'])
        gift_oi = pos_order.items.get(is_free_gift=True)
        self.assertEqual(gift_oi.price, Decimal('0.00'))
        self.assertEqual(gift_oi.cost_price, Decimal('5.00'))
        self.assertEqual(gift_oi.quantity, 1)

        # Free gift cannot be returned/refunded
        ret_lookup = self.client.get(f'/api/orders/customer_returns/lookup/?query={pos_order.invoice_number}')
        self.assertEqual(ret_lookup.status_code, status.HTTP_200_OK)
        gift_lookup_row = next(r for r in ret_lookup.data['items'] if r['id'] == gift_oi.id)
        self.assertFalse(gift_lookup_row['is_eligible'])
        self.assertEqual(gift_lookup_row['policy_type'], 'FREE_GIFT')

        ret_proc = self.client.post(
            '/api/orders/customer_returns/process/',
            {
                'order_id': pos_order.order_id,
                'item_id': gift_oi.id,
                'action': 'RETURN',
                'condition': 'GOOD',
                'quantity': 1,
            },
            format='json',
        )
        self.assertEqual(ret_proc.status_code, status.HTTP_400_BAD_REQUEST)

        # 4. Online Customer Preview, Checkout, and Cancel Rollback
        self.client.force_authenticate(user=self.customer)
        online_prev = self.client.post(
            '/api/orders/checkout_preview/',
            {
                'address_id': self.address.id,
                'items': [{'product_id': self.high_margin_prod.id, 'quantity': 1}],
            },
            format='json',
        )
        self.assertEqual(online_prev.status_code, status.HTTP_200_OK, online_prev.data)
        self.assertIsNotNone(online_prev.data['best_gift'])
        self.assertEqual(online_prev.data['best_gift']['campaign_id'], camp_id)

        online_ord = self.client.post(
            '/api/orders/',
            {
                'address_id': self.address.id,
                'payment_method': 'COD',
                'gift_campaign_id': camp_id,
                'items': [{'product_id': self.high_margin_prod.id, 'quantity': 1}],
            },
            format='json',
        )
        self.assertEqual(online_ord.status_code, status.HTTP_201_CREATED, online_ord.data)
        self.assertEqual(online_ord.data['gift_campaign'], camp_id)
        self.assertEqual(get_available_stock(self.gift_prod, store=self.store), Decimal('8.000'))

        camp = PromotionalGiftCampaign.objects.get(id=camp_id)
        self.assertEqual(camp.times_redeemed, 2)

        # Cancel online order -> restores gift stock & decrements times_redeemed
        cancel_res = self.client.post(f"/api/orders/{online_ord.data['id']}/cancel/")
        self.assertEqual(cancel_res.status_code, status.HTTP_200_OK)
        self.assertEqual(get_available_stock(self.gift_prod, store=self.store), Decimal('9.000'))
        camp.refresh_from_db()
        self.assertEqual(camp.times_redeemed, 1)

        # 5. Analytics reflects free gift count & cost cleanly
        self.client.force_authenticate(user=self.admin)
        disc_stats = self.client.get(f'/api/admin/analytics/discounts/?filter=all&store_id={self.store.id}')
        self.assertEqual(disc_stats.status_code, status.HTTP_200_OK)
        self.assertEqual(disc_stats.data['summary']['free_gifts_orders_count'], 1)
        self.assertEqual(disc_stats.data['summary']['free_gifts_cost'], 5.0)

        # 6. Double-stock safety check: when paid cart itself consumes remaining stock of gift product,
        # preview subtracts paid cart qty so it never promises an out-of-stock free gift
        self.client.force_authenticate(user=self.cashier)
        cart_all_gift_stock = self.client.post(
            '/api/orders/pos_gift_preview/',
            {
                'store_id': self.store.id,
                'items': [
                    {'product_id': self.high_margin_prod.id, 'quantity': 1},
                    {'product_id': self.gift_prod.id, 'quantity': 9},
                ],
            },
            format='json',
        )
        self.assertEqual(cart_all_gift_stock.status_code, status.HTTP_200_OK)
        self.assertIsNone(cart_all_gift_stock.data['best_gift'])
        self.assertIsNone(cart_all_gift_stock.data['near_miss_gift'])

    def test_min_profit_amount_and_unit_discount_preview(self):
        """Free gift must enforce BOTH min profit margin % AND min profit amount ₹, including per-item unit_discount."""
        self.client.force_authenticate(user=self.admin)
        # high_margin_prod selling ₹200, cost ₹150 (profit ₹50/unit); gift_prod cost ₹5
        res = self.client.post(
            '/api/admin/gift-campaigns/',
            {
                'name': 'High Profit Floor Gift',
                'store': self.store.id,
                'channel': 'OFFLINE',
                'gift_product': self.gift_prod.id,
                'gift_quantity': 1,
                'min_order_amount': 100,
                'target_profit_margin_pct': 7,
                'min_profit_amount': 60,
                'auto_apply': True,
                'is_active': True,
            },
            format='json',
        )
        self.assertEqual(res.status_code, status.HTTP_201_CREATED)

        self.client.force_authenticate(user=self.cashier)
        # 1 unit -> gross ₹50 - gift ₹5 = ₹45 (< ₹60 rupee floor even though 22.5% > 7%)
        p_low = self.client.post(
            '/api/orders/pos_gift_preview/',
            {
                'store_id': self.store.id,
                'items': [{'product_id': self.high_margin_prod.id, 'quantity': 1}],
            },
            format='json',
        )
        self.assertEqual(p_low.status_code, status.HTTP_200_OK)
        self.assertIsNone(p_low.data['best_gift'])
        self.assertIsNotNone(p_low.data['near_miss_gift'])
        self.assertIn('₹60', p_low.data['near_miss_gift']['blocked_reason'])

        # 2 units -> gross ₹100 - gift ₹5 = ₹95 (>= ₹60 AND >= 7%) -> UNLOCKS
        p_ok = self.client.post(
            '/api/orders/pos_gift_preview/',
            {
                'store_id': self.store.id,
                'items': [{'product_id': self.high_margin_prod.id, 'quantity': 2}],
            },
            format='json',
        )
        self.assertEqual(p_ok.status_code, status.HTTP_200_OK)
        self.assertIsNotNone(p_ok.data['best_gift'])

        # 2 units with ₹20/unit discount -> profit drops by ₹40 -> ₹55 (< ₹60 floor) -> BLOCKS
        p_disc = self.client.post(
            '/api/orders/pos_gift_preview/',
            {
                'store_id': self.store.id,
                'items': [{'product_id': self.high_margin_prod.id, 'quantity': 2, 'unit_discount': 20}],
            },
            format='json',
        )
        self.assertEqual(p_disc.status_code, status.HTTP_200_OK)
        self.assertIsNone(p_disc.data['best_gift'])
        self.assertIsNotNone(p_disc.data['near_miss_gift'])

