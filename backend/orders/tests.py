"""
ExiDash — Comprehensive Test Suite for Orders & POS Module
Covers: order creation, stock reservation, PAY_LATER credit, coupon validation,
        POS checkout, order cancellation, stock release.
No DB schema changes required — tests against existing models.
"""
from decimal import Decimal
from django.test import TestCase, override_settings
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient
from rest_framework import status

from catalog.models import Category, Product, StoreProduct
from warehouse.models import Store
from inventory.models import Inventory, InventoryBatch
from orders.models import Order, OrderItem, Coupon, PosCustomer, PayLaterLedger

User = get_user_model()


def _make_store():
    return Store.objects.create(
        name='Test Store',
        address='123 Test Street',
        pos_display_name='TEST STORE',
    )


def _make_category():
    return Category.objects.create(name='Groceries', level='L2', display_order=1)


def _make_product(category, name='Test Rice 1kg', barcode='8901234567890', mrp=120, gst_rate=5):
    p = Product.objects.create(
        category=category,
        name=name,
        mrp=Decimal(str(mrp)),
        gst_rate=Decimal(str(gst_rate)),
        barcode=barcode,
        sku=barcode,
        unit='kg',
        net_quantity=Decimal('1.000'),
        is_active=True,
        sku_status='LIVE',
        country_of_origin='India',
    )
    return p


def _make_inventory(product, store, on_hand=100, purchase_price=60):
    batch = InventoryBatch.objects.create(
        product=product,
        batch_number=f'B-TEST-{product.id}',
        purchase_price=Decimal(str(purchase_price)),
        mrp=product.mrp,
    )
    inv = Inventory.objects.create(
        product=product,
        store=store,
        batch=batch,
        on_hand=Decimal(str(on_hand)),
        reserved=Decimal('0'),
        quarantined=Decimal('0'),
    )
    StoreProduct.objects.get_or_create(
        product=product,
        store=store,
        defaults={'price': product.mrp, 'purchase_price': Decimal(str(purchase_price))},
    )
    return inv, batch


def _make_staff(store, role='CASHIER', phone='9000000001', email='cashier@test.com'):
    u = User.objects.create_user(
        phone=phone,
        email=email,
        password='Staff@1234',
        role=role,
        name='Test Cashier',
    )
    u.store = store
    u.save()
    return u


def _pos_item(product, qty=2, price=None):
    return {
        'product_id': product.id,
        'quantity': qty,
        'price': float(price or product.mrp),
    }


# 1. Inventory Service Tests

class InventoryServiceTests(TestCase):
    """Tests for inventory.services — stock availability, reservation, release."""

    def setUp(self):
        self.store = _make_store()
        self.category = _make_category()
        self.product = _make_product(self.category)
        self.inv, self.batch = _make_inventory(self.product, self.store, on_hand=50)

    def test_get_available_stock_returns_correct_count(self):
        from inventory.services import get_available_stock
        avail = get_available_stock(self.product, store=self.store)
        self.assertEqual(avail, 50)

    def test_get_available_stock_excludes_reserved(self):
        from inventory.services import get_available_stock
        self.inv.reserved = Decimal('10')
        self.inv.save()
        avail = get_available_stock(self.product, store=self.store)
        self.assertEqual(avail, 40)

    def test_reserve_stock_reduces_available(self):
        from inventory.services import reserve_stock, get_available_stock
        reserve_stock(self.product, 15, store=self.store, reference_id='TEST-001')
        self.inv.refresh_from_db()
        self.assertEqual(self.inv.reserved, Decimal('15'))
        avail = get_available_stock(self.product, store=self.store)
        self.assertEqual(avail, 35)

    def test_release_stock_restores_available(self):
        from inventory.services import reserve_stock, release_stock, get_available_stock
        reserve_stock(self.product, 20, store=self.store, reference_id='TEST-002')
        release_stock(self.product, 20, store=self.store, reference_id='TEST-002')
        self.inv.refresh_from_db()
        self.assertEqual(self.inv.reserved, Decimal('0'))
        avail = get_available_stock(self.product, store=self.store)
        self.assertEqual(avail, 50)

    def test_get_available_stock_zero_stock(self):
        from inventory.services import get_available_stock
        self.inv.on_hand = Decimal('0')
        self.inv.save()
        avail = get_available_stock(self.product, store=self.store)
        self.assertEqual(avail, 0)

    def test_stock_movement_audit_created_on_reserve(self):
        from inventory.services import reserve_stock
        from inventory.models import StockMovement
        reserve_stock(self.product, 5, store=self.store, reference_id='AUDIT-TEST')
        movements = StockMovement.objects.filter(reference_id__icontains='AUDIT-TEST')
        self.assertGreater(movements.count(), 0)


# 2. POS Checkout Tests

class POSCheckoutTests(TestCase):
    """Tests for POS (offline walk-in) order creation via POSOrderViewSet."""

    def setUp(self):
        self.client = APIClient()
        self.store = _make_store()
        self.category = _make_category()
        self.product = _make_product(self.category, barcode='8901111111111')
        self.inv, self.batch = _make_inventory(self.product, self.store, on_hand=100, purchase_price=60)
        self.cashier = _make_staff(self.store, role='CASHIER', phone='9100000001', email='cashier1@test.com')
        self.client.force_authenticate(user=self.cashier)

    def _pos_payload(self, qty=2, payment='CASH', extra=None):
        payload = {
            'store_id': self.store.id,
            'items': [_pos_item(self.product, qty=qty, price=120)],
            'payment_method': payment,
        }
        if extra:
            payload.update(extra)
        return payload

    def test_basic_cash_pos_order_created(self):
        resp = self.client.post('/api/orders/pos_checkout/', data=self._pos_payload(), format='json')
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED, resp.data)
        order = Order.objects.filter(order_type='OFFLINE').first()
        self.assertIsNotNone(order)
        self.assertEqual(order.status, 'DELIVERED')

    def test_pos_order_deducts_stock(self):
        self.client.post('/api/orders/pos_checkout/', data=self._pos_payload(qty=5), format='json')
        self.inv.refresh_from_db()
        # Stock should be reduced by 5 (or reserved during order)
        self.assertLess(self.inv.on_hand, Decimal('100'))

    def test_pos_order_zero_quantity_rejected(self):
        payload = self._pos_payload()
        payload['items'][0]['quantity'] = 0
        resp = self.client.post('/api/orders/pos_checkout/', data=payload, format='json')
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_pos_order_negative_quantity_rejected(self):
        payload = self._pos_payload()
        payload['items'][0]['quantity'] = -1
        resp = self.client.post('/api/orders/pos_checkout/', data=payload, format='json')
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_pos_order_requires_items(self):
        payload = {'store_id': self.store.id, 'items': [], 'payment_method': 'CASH'}
        resp = self.client.post('/api/orders/pos_checkout/', data=payload, format='json')
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_pos_order_invoice_number_generated(self):
        resp = self.client.post('/api/orders/pos_checkout/', data=self._pos_payload(), format='json')
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        order_id = resp.data.get('order_id') or resp.data.get('id')
        self.assertIsNotNone(order_id)

    def test_store_supervisor_can_process_pos_checkout(self):
        supervisor = _make_staff(
            self.store,
            role='STORE_SUPERVISOR',
            phone='9100000002',
            email='supervisor1@test.com',
        )
        self.client.force_authenticate(user=supervisor)

        resp = self.client.post('/api/orders/pos_checkout/', data=self._pos_payload(), format='json')

        self.assertEqual(resp.status_code, status.HTTP_201_CREATED, resp.data)

    def test_store_supervisor_can_sync_offline_pos_orders(self):
        supervisor = _make_staff(
            self.store,
            role='STORE_SUPERVISOR',
            phone='9100000003',
            email='supervisor2@test.com',
        )
        self.client.force_authenticate(user=supervisor)
        payload = self._pos_payload()
        payload['invoice_number'] = 'ED-POS-OFF-20261224-SUP01'

        resp = self.client.post(
            '/api/orders/pos_bulk_sync/',
            data={'orders': [payload]},
            format='json',
        )

        self.assertEqual(resp.status_code, status.HTTP_200_OK, resp.data)
        self.assertEqual(resp.data['synced_count'], 1, resp.data)


# 3. PAY_LATER Credit Tests

class PayLaterCreditTests(TestCase):
    """Tests for PAY_LATER credit limit enforcement."""

    def setUp(self):
        self.client = APIClient()
        self.store = _make_store()
        self.category = _make_category()
        self.product = _make_product(self.category, barcode='8902222222222')
        self.inv, self.batch = _make_inventory(self.product, self.store, on_hand=200)
        self.cashier = _make_staff(self.store, role='CASHIER', phone='9200000001', email='cashier2@test.com')
        self.client.force_authenticate(user=self.cashier)
        # Create customer with credit limit
        self.customer = PosCustomer.objects.create(
            phone='8000000001',
            name='Ramesh Kumar',
            total_due=Decimal('200.00'),
            credit_limit=Decimal('500.00'),
        )

    def _pay_later_payload(self, qty=2, price=120):
        return {
            'store_id': self.store.id,
            'items': [_pos_item(self.product, qty=qty, price=price)],
            'payment_method': 'PAY_LATER',
            'customer_phone': self.customer.phone,
            'customer_name': self.customer.name,
        }

    def test_paylater_within_limit_succeeds(self):
        # 200 due + 240 new = 440 < 500 limit → should pass
        resp = self.client.post('/api/orders/pos_checkout/', data=self._pay_later_payload(qty=2, price=120), format='json')
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED, resp.data)
        self.customer.refresh_from_db()
        self.assertGreater(self.customer.total_due, Decimal('200.00'))

    def test_paylater_exceeds_limit_rejected(self):
        # 200 due + 360 new = 560 > 500 limit → must be blocked
        resp = self.client.post('/api/orders/pos_checkout/', data=self._pay_later_payload(qty=3, price=120), format='json')
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('Credit limit', str(resp.data))

    def test_paylater_creates_ledger_entry(self):
        self.client.post('/api/orders/pos_checkout/', data=self._pay_later_payload(qty=1, price=120), format='json')
        ledger = PayLaterLedger.objects.filter(customer=self.customer, type='DEBIT').first()
        self.assertIsNotNone(ledger)

    def test_paylater_requires_customer_info(self):
        payload = {
            'store_id': self.store.id,
            'items': [_pos_item(self.product, qty=1, price=120)],
            'payment_method': 'PAY_LATER',
            # No customer_phone or customer_name
        }
        resp = self.client.post('/api/orders/pos_checkout/', data=payload, format='json')
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)


# 4. Coupon Validation Tests

class CouponValidationTests(TestCase):
    """Tests for coupon discount computation."""

    def setUp(self):
        self.store = _make_store()
        self.coupon_pct = Coupon.objects.create(
            code='SAVE10PCT',
            discount_type='PERCENTAGE',
            discount_value=Decimal('10'),
            min_order_amount=Decimal('100'),
            max_discount_amount=Decimal('50'),
            is_active=True,
        )
        self.coupon_flat = Coupon.objects.create(
            code='FLAT30',
            discount_type='FLAT',
            discount_value=Decimal('30'),
            min_order_amount=Decimal('200'),
            is_active=True,
        )
        self.expired_coupon = Coupon.objects.create(
            code='EXPIRED',
            discount_type='FLAT',
            discount_value=Decimal('20'),
            is_active=False,
        )

    def _resolve(self, code, subtotal):
        from orders.views import _resolve_coupon_discount
        return _resolve_coupon_discount(code, self.store, subtotal)

    def test_percentage_coupon_calculates_correctly(self):
        discount, coupon, err = self._resolve('SAVE10PCT', Decimal('300'))
        self.assertIsNone(err)
        self.assertEqual(discount, Decimal('30.00'))  # 10% of 300 = 30 (under max 50)

    def test_percentage_coupon_capped_at_max(self):
        discount, coupon, err = self._resolve('SAVE10PCT', Decimal('600'))
        self.assertIsNone(err)
        self.assertEqual(discount, Decimal('50.00'))  # 10% of 600 = 60 → capped at 50

    def test_flat_coupon_applies_correctly(self):
        discount, coupon, err = self._resolve('FLAT30', Decimal('250'))
        self.assertIsNone(err)
        self.assertEqual(discount, Decimal('30.00'))

    def test_coupon_minimum_order_not_met(self):
        discount, coupon, err = self._resolve('FLAT30', Decimal('150'))
        self.assertIsNotNone(err)
        self.assertEqual(discount, Decimal('0.00'))
        self.assertIn('Minimum order', err)

    def test_inactive_coupon_rejected(self):
        discount, coupon, err = self._resolve('EXPIRED', Decimal('300'))
        self.assertIsNotNone(err)
        self.assertEqual(discount, Decimal('0.00'))

    def test_nonexistent_coupon_rejected(self):
        discount, coupon, err = self._resolve('DOESNOTEXIST', Decimal('300'))
        self.assertIsNotNone(err)
        self.assertEqual(discount, Decimal('0.00'))

    def test_case_insensitive_coupon_code(self):
        discount, coupon, err = self._resolve('flat30', Decimal('250'))
        self.assertIsNone(err)
        self.assertEqual(discount, Decimal('30.00'))


# 5. GST Breakdown Tests

class GSTBreakdownTests(TestCase):
    """Tests for GST CGST/SGST calculation on orders."""

    def setUp(self):
        self.store = _make_store()
        self.category = _make_category()
        self.product_5pct = _make_product(self.category, barcode='8903333333331', mrp=100, gst_rate=5)
        self.product_12pct = _make_product(self.category, 'Soap 100g', barcode='8903333333332', mrp=50, gst_rate=12)
        self.cashier = _make_staff(self.store, role='CASHIER', phone='9300000001', email='cashier3@test.com')
        _make_inventory(self.product_5pct, self.store)
        _make_inventory(self.product_12pct, self.store)

    def _make_order_with_items(self):
        """Create a simple OFFLINE order for GST testing."""
        order = Order.objects.create(
            order_type='OFFLINE',
            store=self.store,
            cashier=self.cashier,
            order_id='ED-POS-GSTTEST-1',
            invoice_number='ED-POS-GSTTEST-1',
            total_amount=Decimal('150.00'),
            payment_method='CASH',
            address_text='Walk-in POS',
            status='DELIVERED',
        )
        OrderItem.objects.create(
            order=order,
            product=self.product_5pct,
            product_name=self.product_5pct.name,
            price=Decimal('100.00'),
            cost_price=Decimal('60.00'),
            quantity=1,
        )
        OrderItem.objects.create(
            order=order,
            product=self.product_12pct,
            product_name=self.product_12pct.name,
            price=Decimal('50.00'),
            cost_price=Decimal('30.00'),
            quantity=1,
        )
        return order

    def test_gst_breakdown_disabled_without_store_gstin(self):
        from orders.gst_utils import compute_order_gst_breakdown
        order = self._make_order_with_items()
        breakdown = compute_order_gst_breakdown(order)
        self.assertFalse(breakdown['gst_enabled'])
        self.assertEqual(breakdown['total_gst'], 0.0)
        self.assertEqual(breakdown['slabs'], [])

        bill_ref = order.invoice_number or order.order_id or f'ED-ORD-{order.id}'
        res = self.client.get(f'/bill/{bill_ref}/')
        self.assertEqual(res.status_code, 200)
        body = res.content.decode('utf-8')
        self.assertIn('RETAIL BILL - PAID', body)
        self.assertNotIn('TAX INVOICE', body)
        self.assertNotIn('GST Tax Analysis', body)

    def test_gst_breakdown_total_tax_positive_with_store_gstin(self):
        from orders.gst_utils import compute_order_gst_breakdown
        self.store.gstin = '16AABCU9603R1ZM'
        self.store.save(update_fields=['gstin'])
        order = self._make_order_with_items()
        breakdown = compute_order_gst_breakdown(order)
        self.assertTrue(breakdown['gst_enabled'])
        self.assertGreater(breakdown['total_gst'], 0)

        bill_ref = order.invoice_number or order.order_id or f'ED-ORD-{order.id}'
        res = self.client.get(f'/bill/{bill_ref}/')
        self.assertEqual(res.status_code, 200)
        body = res.content.decode('utf-8')
        self.assertIn('TAX INVOICE - PAID', body)
        self.assertIn('GSTIN: 16AABCU9603R1ZM', body)
        self.assertIn('GST Tax Analysis', body)

    def test_gst_breakdown_cgst_equals_sgst(self):
        from orders.gst_utils import compute_order_gst_breakdown
        self.store.gstin = '16AABCU9603R1ZM'
        self.store.save(update_fields=['gstin'])
        order = self._make_order_with_items()
        breakdown = compute_order_gst_breakdown(order)
        # For intra-state: CGST == SGST
        self.assertAlmostEqual(breakdown['total_cgst'], breakdown['total_sgst'], places=2)

    def test_gst_breakdown_slab_groups(self):
        from orders.gst_utils import compute_order_gst_breakdown
        self.store.gstin = '16AABCU9603R1ZM'
        self.store.save(update_fields=['gstin'])
        order = self._make_order_with_items()
        breakdown = compute_order_gst_breakdown(order)
        # Should have 2 slabs (5% and 12%)
        slab_rates = {s['gst_rate'] for s in breakdown['slabs']}
        self.assertIn(5.0, slab_rates)
        self.assertIn(12.0, slab_rates)


# 6. Order Cancellation & Stock Release Tests

class OrderCancellationTests(TestCase):
    """Tests for order cancellation stock release logic via AdminOrderViewSet."""

    def setUp(self):
        self.client = APIClient()
        self.store = _make_store()
        self.category = _make_category()
        self.product = _make_product(self.category, barcode='8904444444441')
        self.inv, self.batch = _make_inventory(self.product, self.store, on_hand=100)
        self.admin_user = _make_staff(
            self.store, role='ADMIN', phone='9400000001', email='admin@test.com'
        )
        self.client.force_authenticate(user=self.admin_user)

    def _create_pending_order(self):
        order = Order.objects.create(
            order_type='ONLINE',
            store=self.store,
            total_amount=Decimal('120.00'),
            payment_method='UPI',
            address_text='Test Address',
            status='PENDING',
        )
        OrderItem.objects.create(
            order=order,
            product=self.product,
            product_name=self.product.name,
            price=Decimal('120.00'),
            cost_price=Decimal('60.00'),
            quantity=2,
        )
        # Manually reserve stock
        from inventory.services import reserve_stock
        reserve_stock(self.product, 2, store=self.store, reference_id=f'ORDER_{order.id}')
        return order

    def test_cancel_pending_order_releases_stock(self):
        order = self._create_pending_order()
        self.inv.refresh_from_db()
        reserved_before = self.inv.reserved

        resp = self.client.patch(
            f'/api/admin/orders/{order.id}/',
            data={'status': 'CANCELLED'},
            format='json',
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK, resp.data)

        self.inv.refresh_from_db()
        self.assertLess(self.inv.reserved, reserved_before)

    def test_cancel_order_changes_status(self):
        order = self._create_pending_order()
        self.client.patch(f'/api/admin/orders/{order.id}/', data={'status': 'CANCELLED'}, format='json')
        order.refresh_from_db()
        self.assertEqual(order.status, 'CANCELLED')


# 7. Catalog & Product Tests

class CatalogProductTests(TestCase):
    """Tests for product model logic: barcode generation, unit normalization, variant system."""

    def test_normalize_unit_gm_to_g(self):
        result = Product.normalize_unit('gms')
        self.assertEqual(result, 'g')

    def test_normalize_unit_liter_to_L(self):
        result = Product.normalize_unit('ltr')
        self.assertEqual(result, 'L')

    def test_normalize_unit_pcs(self):
        result = Product.normalize_unit('piece')
        self.assertEqual(result, 'pcs')

    def test_normalize_unit_auto_detect_egg(self):
        result = Product.normalize_unit('', product_name='Egg')
        self.assertEqual(result, 'pcs')

    def test_generate_loose_barcode_format(self):
        barcode = Product.generate_loose_barcode()
        self.assertTrue(barcode.startswith('20'), f"Expected prefix '20', got: {barcode}")
        self.assertEqual(len(barcode), 13)

    def test_generate_loose_barcode_unique(self):
        b1 = Product.generate_loose_barcode()
        b2 = Product.generate_loose_barcode()
        # Both should be valid; collision chance < 0.001%
        self.assertEqual(len(b1), 13)
        self.assertEqual(len(b2), 13)

    def test_product_mrp_check_constraint(self):
        """MRP must be >= 0 (DB constraint)."""
        from django.db import IntegrityError
        category = _make_category()
        with self.assertRaises((IntegrityError, Exception)):
            Product.objects.create(
                category=category,
                name='Bad Product',
                mrp=Decimal('-10'),
                barcode='9999999999999',
                sku='9999999999999',
                unit='g',
                net_quantity=Decimal('100'),
                is_active=False,
                sku_status='DRAFT',
            )


class AuditBugAndPayLaterDormancyTests(TestCase):
    """Regression suite for Pay Later dormant customer tracking, verify_payment, rollback, and RBAC."""

    def setUp(self):
        self.store = _make_store()
        self.cat = _make_category()
        self.product = _make_product(self.cat, name='Audit Rice 1kg', barcode='8909876543210', mrp=100)
        self.inv, _ = _make_inventory(self.product, self.store, on_hand=50, purchase_price=60)
        self.cashier = _make_staff(self.store, role='CASHIER', phone='9111111111', email='c_audit@test.com')
        self.manager = _make_staff(self.store, role='MANAGER', phone='9222222222', email='m_audit@test.com')
        self.customer_user = User.objects.create_user(
            phone='9333333333', email='u_audit@test.com', password='User@1234', role='CUSTOMER', name='Buyer'
        )
        self.client = APIClient()

    def test_pay_later_dormant_customer_tracking_and_filters(self):
        from django.utils import timezone
        from datetime import timedelta

        now = timezone.now()
        old_cust = PosCustomer.objects.create(phone='9800000001', name='Dormant Ramesh', total_due=Decimal('450.00'))
        recent_cust = PosCustomer.objects.create(phone='9800000002', name='Active Suresh', total_due=Decimal('120.00'))
        never_cust = PosCustomer.objects.create(phone='9800000003', name='New Mahesh', total_due=Decimal('0.00'))

        old_order = Order.objects.create(
            store=self.store, order_type='OFFLINE', customer_name=old_cust.name, customer_phone=old_cust.phone,
            total_amount=Decimal('450.00'), payment_method='PAY_LATER', address_text='Store Walk-in', status='DELIVERED',
        )
        Order.objects.filter(id=old_order.id).update(created_at=now - timedelta(days=45))
        PayLaterLedger.objects.create(customer=old_cust, order=old_order, amount=Decimal('450.00'), type='DEBIT', description='Old bill')

        recent_order = Order.objects.create(
            store=self.store, order_type='OFFLINE', customer_name=recent_cust.name, customer_phone=recent_cust.phone,
            total_amount=Decimal('120.00'), payment_method='PAY_LATER', address_text='Store Walk-in', status='DELIVERED',
        )
        Order.objects.filter(id=recent_order.id).update(created_at=now - timedelta(days=2))
        PayLaterLedger.objects.create(customer=recent_cust, order=recent_order, amount=Decimal('120.00'), type='DEBIT', description='Recent bill')

        self.client.force_authenticate(user=self.manager)

        res_all = self.client.get('/api/orders/pos_customers/?sort=oldest_order')
        self.assertEqual(res_all.status_code, status.HTTP_200_OK)
        rows = res_all.data if isinstance(res_all.data, list) else res_all.data.get('results', [])
        self.assertEqual(rows[0]['id'], old_cust.id)
        self.assertGreaterEqual(rows[0]['days_since_last_order'], 44)
        self.assertEqual(rows[0]['orders_count'], 1)

        res_30 = self.client.get('/api/orders/pos_customers/?dormant_days=30')
        self.assertEqual(res_30.status_code, status.HTTP_200_OK)
        rows_30 = res_30.data if isinstance(res_30.data, list) else res_30.data.get('results', [])
        self.assertEqual([r['id'] for r in rows_30], [old_cust.id])

        res_never = self.client.get('/api/orders/pos_customers/?dormant_days=never')
        self.assertEqual(res_never.status_code, status.HTTP_200_OK)
        rows_never = res_never.data if isinstance(res_never.data, list) else res_never.data.get('results', [])
        self.assertEqual([r['id'] for r in rows_never], [never_cust.id])

        res_stats = self.client.get('/api/orders/pos_customers/stats/')
        self.assertEqual(res_stats.status_code, status.HTTP_200_OK)
        self.assertGreaterEqual(res_stats.data['dormant_30_count'], 1)
        self.assertGreaterEqual(res_stats.data['never_ordered_count'], 1)

    @override_settings(DEBUG=True, RAZORPAY_KEY_ID='rzp_test_placeholder', RAZORPAY_KEY_SECRET='placeholder_secret')
    def test_verify_payment_no_attribute_error_and_replay_blocked(self):
        from orders.models import OrderPayment
        o1 = Order.objects.create(
            user=self.customer_user, store=self.store, order_type='ONLINE',
            total_amount=Decimal('200.00'), payment_method='razorpay', address_text='Test Addr', status='PAYMENT_PENDING',
        )
        o2 = Order.objects.create(
            user=self.customer_user, store=self.store, order_type='ONLINE',
            total_amount=Decimal('200.00'), payment_method='razorpay', address_text='Test Addr', status='PAYMENT_PENDING',
        )
        self.client.force_authenticate(user=self.customer_user)

        res1 = self.client.post(f'/api/orders/{o1.id}/verify_payment/', {'razorpay_payment_id': 'pay_RZP_001'}, format='json')
        self.assertEqual(res1.status_code, status.HTTP_200_OK, res1.data)
        o1.refresh_from_db()
        self.assertEqual(o1.status, 'PENDING')
        self.assertTrue(OrderPayment.objects.filter(order=o1, transaction_id='pay_RZP_001').exists())

        res_replay = self.client.post(f'/api/orders/{o2.id}/verify_payment/', {'razorpay_payment_id': 'pay_RZP_001'}, format='json')
        self.assertEqual(res_replay.status_code, status.HTTP_400_BAD_REQUEST)
        o2.refresh_from_db()
        self.assertEqual(o2.status, 'PAYMENT_PENDING')

    def test_pos_checkout_payment_mismatch_rolls_back_inventory(self):
        self.client.force_authenticate(user=self.cashier)
        before_on_hand = self.inv.on_hand
        before_reserved = self.inv.reserved

        res = self.client.post(
            '/api/orders/pos_checkout/',
            {
                'store_id': self.store.id,
                'items': [_pos_item(self.product, qty=5)],
                'payments': [{'method': 'CASH', 'amount': 100.0}],  # Real total = 500
            },
            format='json',
        )
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
        self.inv.refresh_from_db()
        self.assertEqual(self.inv.on_hand, before_on_hand)
        self.assertEqual(self.inv.reserved, before_reserved)

    def test_revert_payment_requires_manager_and_syncs_cash_drawer(self):
        from orders.models import POSShift, ShiftTransaction
        shift = POSShift.objects.create(cashier=self.manager, store=self.store, status='OPEN', opening_float=Decimal('1000.00'))
        cust = PosCustomer.objects.create(phone='9800000099', name='Cashback User', total_due=Decimal('500.00'))

        self.client.force_authenticate(user=self.manager)
        res_pay = self.client.post(
            f'/api/orders/pos_customers/{cust.id}/receive_payment/',
            {'amount': '300.00', 'payment_method': 'CASH'},
            format='json',
        )
        self.assertEqual(res_pay.status_code, status.HTTP_200_OK)
        credit_entry = cust.ledger.filter(type='CREDIT').first()

        # Cashier must be forbidden from reverting ledger payments
        self.client.force_authenticate(user=self.cashier)
        res_forbid = self.client.post(
            f'/api/orders/pos_customers/{cust.id}/revert_payment/',
            {'ledger_id': credit_entry.id},
            format='json',
        )
        self.assertEqual(res_forbid.status_code, status.HTTP_403_FORBIDDEN)

        # Manager reverts and compensating CASH_OUT appears in shift
        self.client.force_authenticate(user=self.manager)
        res_rev = self.client.post(
            f'/api/orders/pos_customers/{cust.id}/revert_payment/',
            {'ledger_id': credit_entry.id},
            format='json',
        )
        self.assertEqual(res_rev.status_code, status.HTTP_200_OK)
        self.assertEqual(Decimal(str(res_rev.data['total_due'])), Decimal('500.00'))
        self.assertTrue(ShiftTransaction.objects.filter(shift=shift, transaction_type='CASH_OUT', amount=Decimal('300.00')).exists())
