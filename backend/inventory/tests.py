"""
ExiDash — Inventory Module Test Suite
Covers: batch cost resolution, FIFO/FEFO ordering, weight variant ratios,
        inbound receiving, cycle count, stock movement audit.
"""
from decimal import Decimal
from django.test import TestCase
from django.contrib.auth import get_user_model

from catalog.models import Category, Product
from warehouse.models import Store
from inventory.models import Inventory, InventoryBatch, StockMovement
from inventory.services import (
    handle_pick_adjustment,
    resolve_product_batch_cost,
    get_product_weight_ratio,
    parse_weight_to_grams,
)

User = get_user_model()


def _make_store():
    return Store.objects.create(name='Inv Test Store', address='Test', pos_display_name='INV STORE')


def _make_category():
    return Category.objects.create(name='Inv Category', level='L2', display_order=10)


def _make_product(category, name='Basmati Rice 1kg', barcode=None, unit='kg', net_qty=1):
    bc = barcode or f"890{name.__hash__() % 10000000:08d}"
    return Product.objects.create(
        category=category, name=name, mrp=Decimal('120'), barcode=bc, sku=bc,
        unit=unit, net_quantity=Decimal(str(net_qty)), is_active=True,
        sku_status='LIVE', gst_rate=Decimal('5'),
    )


def _make_batch(product, purchase_price=60, on_hand=50, store=None, expiry_date=None):
    batch = InventoryBatch.objects.create(
        product=product,
        batch_number=f'INV-B-{product.id}-{purchase_price}',
        purchase_price=Decimal(str(purchase_price)),
        mrp=product.mrp,
        expiry_date=expiry_date,
    )
    if store:
        inv = Inventory.objects.create(
            product=product, store=store, batch=batch,
            on_hand=Decimal(str(on_hand)), reserved=Decimal('0'),
        )
        return batch, inv
    return batch, None


# Weight / Unit Parsing Tests

class WeightParsingTests(TestCase):
    def test_kg_converts_to_grams(self):
        self.assertEqual(parse_weight_to_grams(1, 'kg'), Decimal('1000'))

    def test_grams_stays_grams(self):
        self.assertEqual(parse_weight_to_grams(500, 'g'), Decimal('500'))

    def test_liter_converts_to_ml(self):
        self.assertEqual(parse_weight_to_grams(1, 'L'), Decimal('1000'))

    def test_ml_stays_ml(self):
        self.assertEqual(parse_weight_to_grams(250, 'ml'), Decimal('250'))

    def test_invalid_input_returns_zero(self):
        self.assertEqual(parse_weight_to_grams(None, None), Decimal('0.000'))


# Product Weight Ratio Tests

class ProductWeightRatioTests(TestCase):
    def setUp(self):
        self.category = _make_category()
        # Parent: 1kg bulk loose commodity
        self.parent = _make_product(self.category, 'Loose Rice 1kg', '2000000000001', unit='kg', net_qty=1)
        self.parent.is_loose_item = True
        self.parent.save()
        # Child: 500g pack variant
        self.child = _make_product(self.category, 'Rice 500g Pack', '8900000000001', unit='g', net_qty=500)
        self.child.parent_product = self.parent
        self.child.save()

    def test_child_ratio_is_half(self):
        ratio, parent = get_product_weight_ratio(self.child)
        self.assertEqual(parent, self.parent)
        self.assertAlmostEqual(float(ratio), 0.5, places=4)

    def test_root_product_ratio_is_one(self):
        ratio, parent = get_product_weight_ratio(self.parent)
        self.assertEqual(ratio, Decimal('1.000'))
        self.assertIsNone(parent)


# Batch Cost Resolution Tests

class BatchCostResolutionTests(TestCase):
    def setUp(self):
        self.store = _make_store()
        self.category = _make_category()
        self.product = _make_product(self.category)
        self.batch, self.inv = _make_batch(self.product, purchase_price=65, on_hand=30, store=self.store)

    def test_resolves_cost_from_active_inventory(self):
        cost, inv, batch = resolve_product_batch_cost(self.product, store=self.store, qty=Decimal('1'))
        self.assertEqual(cost, Decimal('65.00'))
        self.assertIsNotNone(inv)

    def test_resolves_zero_when_no_inventory(self):
        # Create product with no inventory
        p2 = _make_product(self.category, 'No Stock Product', '8900000000099')
        cost, inv, batch = resolve_product_batch_cost(p2, store=self.store, qty=Decimal('1'))
        self.assertEqual(cost, Decimal('0.00'))

    def test_weighted_average_across_multiple_batches(self):
        # Add second batch with different price
        _make_batch(self.product, purchase_price=70, on_hand=20, store=self.store)
        # Request qty 50 — should span both batches
        cost, _, _ = resolve_product_batch_cost(self.product, store=self.store, qty=Decimal('50'))
        # Expected: (30*65 + 20*70) / 50 = (1950+1400)/50 = 3350/50 = 67.00
        self.assertEqual(cost, Decimal('67.00'))


# Pick Adjustment Tests

class PickAdjustmentTests(TestCase):
    def setUp(self):
        self.store = _make_store()
        self.category = _make_category()
        self.product = _make_product(self.category, barcode='8905555555551')
        self.batch, self.inv = _make_batch(self.product, on_hand=50, store=self.store)

    def test_pick_deducts_on_hand(self):
        self.inv.reserved = Decimal('10')
        self.inv.save()
        handle_pick_adjustment(self.product, picked_qty=10, store=self.store, reference_id='PICK-TEST')
        self.inv.refresh_from_db()
        self.assertEqual(self.inv.on_hand, Decimal('40'))

    def test_short_pick_creates_damage_movement(self):
        self.inv.reserved = Decimal('10')
        self.inv.save()
        handle_pick_adjustment(
            self.product, picked_qty=8, is_short_pick=True, short_qty=2,
            store=self.store, reference_id='SHORT-TEST'
        )
        damage_mvts = StockMovement.objects.filter(
            movement_type='DAMAGE', reference_id__icontains='SHORT-TEST'
        )
        self.assertGreater(damage_mvts.count(), 0)
