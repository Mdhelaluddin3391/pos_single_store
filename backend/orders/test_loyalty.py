from decimal import Decimal
from django.test import TestCase
from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APIClient

from catalog.models import Category, Product, StoreProduct
from inventory.models import Inventory, InventoryBatch
from orders.models import (
    Order,
    PosCustomer,
    PosLoyaltyMilestone,
    PosLoyaltyRedemption,
)
from vendors.models import Vendor
from warehouse.models import Store

User = get_user_model()


class PosLoyaltyMilestoneSystemTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.store = Store.objects.create(
            name='Loyalty Test Store',
            address='Test Market Road',
            pos_display_name='LOYALTY STORE',
            pos_loyalty_enabled=True,
            min_profit_floor_pct=Decimal('8.00'),
        )
        self.category = Category.objects.create(name='FMCG', level='L2', display_order=1)

        # Store-owned item: Selling 100, Cost 80 (20% margin)
        self.prod_high = Product.objects.create(
            category=self.category,
            name='Store Own Biscuits',
            mrp=Decimal('100.00'),
            gst_rate=Decimal('5.00'),
            barcode='8909000000001',
            sku='SKU-OWN-1',
            unit='pcs',
            net_quantity=Decimal('1.000'),
            is_active=True,
            sku_status='LIVE',
            country_of_origin='India',
        )
        self.dist_vendor = Vendor.objects.create(
            name='Metro Distributor',
            phone='9811111111',
            vendor_type='COMPANY_DISTRIBUTOR',
        )
        self.batch_high = InventoryBatch.objects.create(
            product=self.prod_high,
            batch_number='B-HIGH-1',
            purchase_price=Decimal('80.00'),
            mrp=Decimal('100.00'),
            vendor=self.dist_vendor,
        )
        Inventory.objects.create(
            product=self.prod_high,
            store=self.store,
            batch=self.batch_high,
            vendor=self.dist_vendor,
            on_hand=Decimal('200'),
            reserved=Decimal('0'),
            quarantined=Decimal('0'),
        )
        StoreProduct.objects.create(
            product=self.prod_high,
            store=self.store,
            price=Decimal('100.00'),
            purchase_price=Decimal('80.00'),
        )

        # Low-margin store-owned item: Selling 100, Cost 94 (6% margin, below 8% floor on single bill)
        self.prod_low = Product.objects.create(
            category=self.category,
            name='Store Cooking Oil',
            mrp=Decimal('100.00'),
            gst_rate=Decimal('5.00'),
            barcode='8909000000002',
            sku='SKU-LOW-1',
            unit='pcs',
            net_quantity=Decimal('1.000'),
            is_active=True,
            sku_status='LIVE',
            country_of_origin='India',
        )
        self.batch_low = InventoryBatch.objects.create(
            product=self.prod_low,
            batch_number='B-LOW-1',
            purchase_price=Decimal('94.00'),
            mrp=Decimal('100.00'),
        )
        Inventory.objects.create(
            product=self.prod_low,
            store=self.store,
            batch=self.batch_low,
            on_hand=Decimal('200'),
            reserved=Decimal('0'),
            quarantined=Decimal('0'),
        )
        StoreProduct.objects.create(
            product=self.prod_low,
            store=self.store,
            price=Decimal('100.00'),
            purchase_price=Decimal('94.00'),
        )

        # Consignment vendor item (MUST BE EXCLUDED)
        self.consign_vendor = Vendor.objects.create(
            name='Consignment Bakery',
            phone='9822222222',
            vendor_type='CONSIGNMENT_PARTNER',
            default_commission_percentage=Decimal('15.00'),
        )
        self.prod_consign = Product.objects.create(
            category=self.category,
            name='Vendor Cake',
            mrp=Decimal('400.00'),
            gst_rate=Decimal('5.00'),
            barcode='8909000000003',
            sku='SKU-CON-1',
            unit='pcs',
            net_quantity=Decimal('1.000'),
            is_active=True,
            sku_status='LIVE',
            country_of_origin='India',
        )
        self.batch_consign = InventoryBatch.objects.create(
            product=self.prod_consign,
            batch_number='B-CON-1',
            purchase_price=Decimal('300.00'),
            mrp=Decimal('400.00'),
            vendor=self.consign_vendor,
        )
        Inventory.objects.create(
            product=self.prod_consign,
            store=self.store,
            batch=self.batch_consign,
            vendor=self.consign_vendor,
            on_hand=Decimal('100'),
            reserved=Decimal('0'),
            quarantined=Decimal('0'),
        )
        StoreProduct.objects.create(
            product=self.prod_consign,
            store=self.store,
            price=Decimal('400.00'),
            purchase_price=Decimal('300.00'),
        )

        self.cashier = User.objects.create_user(
            phone='9000000011',
            email='cashier_loyalty@test.com',
            password='Password@123',
            role='CASHIER',
            name='Loyalty Cashier',
        )
        self.cashier.store = self.store
        self.cashier.save()

        self.manager = User.objects.create_user(
            phone='9000000012',
            email='manager_loyalty@test.com',
            password='Password@123',
            role='MANAGER',
            name='Loyalty Manager',
        )
        self.manager.store = self.store
        self.manager.save()

        self.m500 = PosLoyaltyMilestone.objects.get(spend_threshold=Decimal('500.00'))
        self.m1000 = PosLoyaltyMilestone.objects.get(spend_threshold=Decimal('1000.00'))

    def test_phone_required_for_preview_and_self_phone_blocked(self):
        self.client.force_authenticate(user=self.cashier)
        # 1. Without phone number -> phone_selected=False, not eligible
        res = self.client.post(
            '/api/orders/pos_loyalty_preview/',
            {
                'store_id': self.store.id,
                'customer_phone': '',
                'items': [{'product_id': self.prod_high.id, 'quantity': 6}],
            },
            format='json',
        )
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertFalse(res.data['phone_selected'])
        self.assertFalse(res.data['eligible'])

        # 2. Cashier's own phone -> blocked
        res_self = self.client.post(
            '/api/orders/pos_loyalty_preview/',
            {
                'store_id': self.store.id,
                'customer_phone': self.cashier.phone,
                'items': [{'product_id': self.prod_high.id, 'quantity': 6}],
            },
            format='json',
        )
        self.assertEqual(res_self.status_code, status.HTTP_200_OK)
        self.assertFalse(res_self.data['eligible'])
        self.assertIn('own phone', res_self.data['reason'].lower())

    def test_cumulative_progression_and_lifetime_profit_floor(self):
        self.client.force_authenticate(user=self.cashier)
        cust_phone = '9876543210'

        # Order 1: 6x prod_high = Rs.600 (Cost 480, Gross Profit 120; 8% floor = 48 -> Excess = 72)
        # Starter 500 milestone shares 40% of 72 = Rs.28.80 suggested
        res_prev1 = self.client.post(
            '/api/orders/pos_loyalty_preview/',
            {
                'store_id': self.store.id,
                'customer_phone': cust_phone,
                'customer_name': 'Rahul',
                'items': [{'product_id': self.prod_high.id, 'quantity': 6}],
            },
            format='json',
        )
        self.assertEqual(res_prev1.status_code, status.HTTP_200_OK)
        self.assertTrue(res_prev1.data['eligible'])
        self.assertEqual(res_prev1.data['unlocked_milestone']['id'], self.m500.id)
        self.assertAlmostEqual(res_prev1.data['excess_profit_pool'], 72.0, places=2)
        self.assertAlmostEqual(res_prev1.data['suggested_discount'], 28.80, places=2)

        # Checkout Order 1 applying the 500 milestone discount
        res_ord1 = self.client.post(
            '/api/orders/pos_checkout/',
            {
                'store_id': self.store.id,
                'customer_phone': cust_phone,
                'customer_name': 'Rahul',
                'payment_method': 'CASH',
                'loyalty_milestone_id': self.m500.id,
                'loyalty_discount_amount': 28.80,
                'items': [{'product_id': self.prod_high.id, 'quantity': 6}],
            },
            format='json',
        )
        self.assertEqual(res_ord1.status_code, status.HTTP_201_CREATED)
        self.assertAlmostEqual(float(res_ord1.data['loyalty_discount_applied']), 28.80, places=2)
        self.assertAlmostEqual(float(res_ord1.data['total_amount']), 571.20, places=2)

        # Order 2: Normal shopping Rs.300 (cumulative 571.20 + 300 = 871.20 < 1000) -> no milestone unlocked yet
        res_prev2 = self.client.post(
            '/api/orders/pos_loyalty_preview/',
            {
                'store_id': self.store.id,
                'customer_phone': cust_phone,
                'items': [{'product_id': self.prod_high.id, 'quantity': 3}],
            },
            format='json',
        )
        self.assertFalse(res_prev2.data['eligible'])
        self.assertIsNone(res_prev2.data['unlocked_milestone'])
        self.assertEqual(res_prev2.data['next_milestone']['id'], self.m1000.id)

        res_ord2 = self.client.post(
            '/api/orders/pos_checkout/',
            {
                'store_id': self.store.id,
                'customer_phone': cust_phone,
                'payment_method': 'UPI',
                'items': [{'product_id': self.prod_high.id, 'quantity': 3}],
            },
            format='json',
        )
        self.assertEqual(res_ord2.status_code, status.HTTP_201_CREATED)

        # Order 3: 2x low-margin oil (Rs.200, cost 188 -> today profit only 12 = 6% < 8%)
        # Because lifetime gross profit is checked (120 + 60 + 12 - 28.80 = 163.20 vs 8% of 1100 = 88 -> pool = 75.20),
        # Silver 1000 milestone unlocks and suggests 55% of 75.20 = 41.36!
        res_prev3 = self.client.post(
            '/api/orders/pos_loyalty_preview/',
            {
                'store_id': self.store.id,
                'customer_phone': cust_phone,
                'items': [{'product_id': self.prod_low.id, 'quantity': 2}],
            },
            format='json',
        )
        self.assertTrue(res_prev3.data['eligible'])
        self.assertEqual(res_prev3.data['unlocked_milestone']['id'], self.m1000.id)
        self.assertAlmostEqual(res_prev3.data['excess_profit_pool'], 75.20, places=2)
        self.assertAlmostEqual(res_prev3.data['suggested_discount'], 41.36, places=2)

        # Even if API tampers discount above max_safe_discount (e.g. 500), backend clamps to 75.20 keeping 8% floor intact!
        res_ord3 = self.client.post(
            '/api/orders/pos_checkout/',
            {
                'store_id': self.store.id,
                'customer_phone': cust_phone,
                'payment_method': 'CASH',
                'loyalty_milestone_id': self.m1000.id,
                'loyalty_discount_amount': 500.00,
                'items': [{'product_id': self.prod_low.id, 'quantity': 2}],
            },
            format='json',
        )
        self.assertEqual(res_ord3.status_code, status.HTTP_201_CREATED)
        self.assertAlmostEqual(float(res_ord3.data['loyalty_discount_applied']), 75.20, places=2)

        # Verify Admin 10% floor change immediately adjusts floor calculation
        self.client.force_authenticate(user=self.manager)
        res_patch = self.client.patch(
            f'/api/admin/stores/{self.store.id}/',
            {'min_profit_floor_pct': '10.00'},
            format='json',
        )
        self.assertEqual(res_patch.status_code, status.HTTP_200_OK)
        self.store.refresh_from_db()
        self.assertEqual(self.store.min_profit_floor_pct, Decimal('10.00'))

    def test_consignment_vendor_excluded_and_distributor_included(self):
        self.client.force_authenticate(user=self.cashier)
        # Cart has 2x prod_consign (Rs.800 consignment) + 3x prod_high (Rs.300 distributor store-owned)
        # Only Rs.300 counts toward spend -> Rs.500 milestone NOT unlocked!
        res = self.client.post(
            '/api/orders/pos_loyalty_preview/',
            {
                'store_id': self.store.id,
                'customer_phone': '9812345678',
                'items': [
                    {'product_id': self.prod_consign.id, 'quantity': 2},
                    {'product_id': self.prod_high.id, 'quantity': 3},
                ],
            },
            format='json',
        )
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertAlmostEqual(res.data['cart_eligible_subtotal'], 300.0, places=2)
        self.assertAlmostEqual(res.data['cart_excluded_consignment_subtotal'], 800.0, places=2)
        self.assertAlmostEqual(res.data['combined_spend'], 300.0, places=2)
        self.assertFalse(res.data['eligible'])

    def test_pay_later_counts_only_after_payment_received(self):
        self.client.force_authenticate(user=self.cashier)
        pl_phone = '9898989898'

        # Customer buys Rs.1000 on PAY_LATER -> unpaid, so 0 spend recognized!
        res_pl = self.client.post(
            '/api/orders/pos_checkout/',
            {
                'store_id': self.store.id,
                'customer_phone': pl_phone,
                'customer_name': 'Udhar User',
                'payment_method': 'PAY_LATER',
                'items': [{'product_id': self.prod_high.id, 'quantity': 10}],
            },
            format='json',
        )
        self.assertEqual(res_pl.status_code, status.HTTP_201_CREATED)

        # Next visit with 1x prod_high (Rs.100 Cash): unpaid Rs.1000 Pay Later MUST NOT count!
        res_prev_unpaid = self.client.post(
            '/api/orders/pos_loyalty_preview/',
            {
                'store_id': self.store.id,
                'customer_phone': pl_phone,
                'items': [{'product_id': self.prod_high.id, 'quantity': 1}],
            },
            format='json',
        )
        self.assertAlmostEqual(res_prev_unpaid.data['history_spend'], 0.0, places=2)
        self.assertAlmostEqual(res_prev_unpaid.data['unpaid_pay_later_spend'], 1000.0, places=2)
        self.assertFalse(res_prev_unpaid.data['eligible'])

        # Customer pays Rs.600 toward Pay Later due -> Rs.600 realized, unlocking Rs.500 milestone!
        cust = PosCustomer.objects.get(phone=pl_phone)
        res_pay = self.client.post(
            f'/api/orders/pos_customers/{cust.id}/receive_payment/',
            {'amount': '600.00', 'payment_method': 'UPI'},
            format='json',
        )
        self.assertEqual(res_pay.status_code, status.HTTP_200_OK)

        res_prev_paid = self.client.post(
            '/api/orders/pos_loyalty_preview/',
            {
                'store_id': self.store.id,
                'customer_phone': pl_phone,
                'items': [{'product_id': self.prod_high.id, 'quantity': 1}],
            },
            format='json',
        )
        self.assertAlmostEqual(res_prev_paid.data['history_spend'], 600.0, places=2)
        self.assertTrue(res_prev_paid.data['eligible'])
        self.assertEqual(res_prev_paid.data['unlocked_milestone']['id'], self.m500.id)

        # Manager reverts the payment -> realized spend returns to 0, milestone locks again
        self.client.force_authenticate(user=self.manager)
        credit_entry = cust.ledger.filter(type='CREDIT').first()
        res_rev = self.client.post(
            f'/api/orders/pos_customers/{cust.id}/revert_payment/',
            {'ledger_id': credit_entry.id},
            format='json',
        )
        self.assertEqual(res_rev.status_code, status.HTTP_200_OK)
        cust.refresh_from_db()
        self.assertEqual(cust.lifetime_eligible_spend, Decimal('0.00'))

    def test_full_return_reverses_milestone_redemption(self):
        self.client.force_authenticate(user=self.cashier)
        ret_phone = '9811223344'

        # Make prod_high returnable for this test
        self.prod_high.is_exchangeable = True
        self.prod_high.policy_type = 'RETURN_AND_EXCHANGE'
        self.prod_high.return_window_days = 7
        self.prod_high.save()

        # Order Rs.600 and claim Rs.500 milestone
        res_ord = self.client.post(
            '/api/orders/pos_checkout/',
            {
                'store_id': self.store.id,
                'customer_phone': ret_phone,
                'payment_method': 'CASH',
                'loyalty_milestone_id': self.m500.id,
                'loyalty_discount_amount': 28.80,
                'items': [{'product_id': self.prod_high.id, 'quantity': 6}],
            },
            format='json',
        )
        self.assertEqual(res_ord.status_code, status.HTTP_201_CREATED)
        order_id_str = res_ord.data['order_id']
        order_obj = Order.objects.get(order_id=order_id_str)
        order_item = order_obj.items.first()
        self.assertTrue(PosLoyaltyRedemption.objects.filter(order=order_obj, status='APPLIED').exists())

        # Return all 6 units -> redemption must become REVERSED
        self.client.force_authenticate(user=self.manager)
        res_ret = self.client.post(
            '/api/orders/customer_returns/process/',
            {
                'order_id': order_id_str,
                'item_id': order_item.id,
                'action': 'RETURN',
                'condition': 'GOOD',
                'quantity': 6,
            },
            format='json',
        )
        self.assertEqual(res_ret.status_code, status.HTTP_200_OK)
        redemp = PosLoyaltyRedemption.objects.get(order=order_obj)
        self.assertEqual(redemp.status, 'REVERSED')
        cust = PosCustomer.objects.get(phone=ret_phone)
        self.assertEqual(cust.last_milestone_claimed, Decimal('0.00'))

    def test_milestone_min_cart_min_profit_amount_and_unit_discount(self):
        """Loyalty milestones enforce min_cart_amount, min_profit_amount (₹), and per-item unit_discount."""
        self.store.min_profit_floor_amount = Decimal('80.00')
        self.store.save()

        # Milestone requires ₹500 cumulative spend, min ₹300 current bill, and ₹100 min profit kept
        self.m500.min_cart_amount = Decimal('300.00')
        self.m500.min_profit_amount = Decimal('100.00')
        self.m500.save()

        test_phone = '9876500112'
        self.client.force_authenticate(user=self.cashier)
        # prod_high selling ₹100, cost ₹80 (profit ₹20/unit). 6 units = ₹600 spend, ₹120 gross profit.
        # Floor is max(8% of 600 = ₹48, ₹100) = ₹100 -> excess pool ₹20 -> suggested ₹10 (50% share)
        res_ok = self.client.post(
            '/api/orders/pos_loyalty_preview/',
            {
                'store_id': self.store.id,
                'customer_phone': test_phone,
                'items': [{'product_id': self.prod_high.id, 'quantity': 6}],
            },
            format='json',
        )
        self.assertEqual(res_ok.status_code, 200)
        self.assertTrue(res_ok.data['eligible'])
        self.assertEqual(res_ok.data['min_profit_floor_amount'], 100.0)
        self.assertAlmostEqual(res_ok.data['excess_profit_pool'], 20.0, places=2)

        # Giving ₹5/unit discount reduces profit by ₹30 (to ₹90 < ₹100 floor) -> blocked
        res_disc = self.client.post(
            '/api/orders/pos_loyalty_preview/',
            {
                'store_id': self.store.id,
                'customer_phone': test_phone,
                'items': [{'product_id': self.prod_high.id, 'quantity': 6, 'unit_discount': 5}],
            },
            format='json',
        )
        self.assertEqual(res_disc.status_code, 200)
        self.assertFalse(res_disc.data['eligible'])
        self.assertIn('₹100', res_disc.data['reason'])

        # Manager on assigned store can create store-scoped milestone
        self.client.force_authenticate(user=self.manager)
        res_mgr = self.client.post(
            '/api/admin/pos-loyalty-milestones/',
            {
                'name': 'Store VIP Tier',
                'spend_threshold': 3000,
                'min_cart_amount': 200,
                'min_profit_margin_pct': 10,
                'min_profit_amount': 50,
                'profit_pool_share_pct': 40,
            },
            format='json',
        )
        self.assertEqual(res_mgr.status_code, 201)
        self.assertEqual(res_mgr.data['store'], self.store.id)

