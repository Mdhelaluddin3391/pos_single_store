from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from catalog.barcode_services import find_product_by_barcode
from catalog.models import Brand, Category, Product, StoreProduct
from core.tasks import send_daily_vendor_sales_digest_task, sync_rider_locations_to_db_task
from core.utils.geofence import GEOFENCE_CACHE_KEY, find_store_and_zone_for_point
from delivery.models import RiderProfile
from inventory.models import Inventory
from orders.models import Order, OrderItem
from orders.views import get_default_store_qr_payload
from vendors.models import Vendor
from warehouse.models import Bin, DeliveryZone, Rack, Shelf, Store, Zone

User = get_user_model()


class PerformanceAndCacheOptimizationTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.store = Store.objects.create(
            name='Perf Store',
            address='123 Perf Road',
            short_code='PRF',
            latitude=Decimal('22.572600'),
            longitude=Decimal('88.363900'),
            delivery_radius_km=Decimal('5.00'),
            delivery_status='OPEN',
            upi_id='perf@upi',
            is_active=True,
        )
        self.zone = DeliveryZone.objects.create(
            store=self.store,
            name='Perf Zone',
            zone_type='CIRCLE',
            coordinates={'center': [22.5726, 88.3639], 'radius_km': 5.0},
            is_active=True,
        )
        self.admin = User.objects.create_user(
            phone='9998887701',
            email='perf_admin@exidash.test',
            password='pass1234',
            role='ADMIN',
            is_staff=True,
            is_superuser=True,
            store=self.store,
        )
        self.brand = Brand.objects.create(name='PerfBrand')
        self.category = Category.objects.create(name='PerfCategory')
        self.p1 = Product.objects.create(
            name='Perf Milk',
            category=self.category,
            brand=self.brand,
            mrp=Decimal('50.00'),
            barcode='8901112223334',
            sku='PERF-MILK-1',
            is_active=True,
        )
        self.p2 = Product.objects.create(
            name='Perf Bread',
            category=self.category,
            brand=self.brand,
            mrp=Decimal('40.00'),
            barcode='8901112223335',
            sku='PERF-BREAD-1',
            is_active=True,
        )
        self.p3 = Product.objects.create(
            name='Perf Butter',
            category=self.category,
            brand=self.brand,
            mrp=Decimal('60.00'),
            barcode='8901112223336',
            sku='PERF-BUTTER-1',
            is_active=True,
        )

        StoreProduct.objects.create(store=self.store, product=self.p1, price=Decimal('48.00'), is_active=True)
        StoreProduct.objects.create(store=self.store, product=self.p2, price=Decimal('38.00'), is_active=True)
        StoreProduct.objects.create(store=self.store, product=self.p3, price=Decimal('58.00'), is_active=True)

        w_zone = Zone.objects.create(store=self.store, name='Main', code='MN')
        rack = Rack.objects.create(zone=w_zone, rack_number=1)
        shelf = Shelf.objects.create(rack=rack, shelf_code='S1', level=1)
        bin_1 = Bin.objects.create(shelf=shelf, bin_number=1)
        bin_2 = Bin.objects.create(shelf=shelf, bin_number=2)
        bin_3 = Bin.objects.create(shelf=shelf, bin_number=3)

        # p1: out of stock (0), p2: low stock (5), p3: in stock (15)
        Inventory.objects.create(store=self.store, product=self.p1, bin=bin_1, on_hand=0)
        Inventory.objects.create(store=self.store, product=self.p2, bin=bin_2, on_hand=5)
        Inventory.objects.create(store=self.store, product=self.p3, bin=bin_3, on_hand=15)

    def test_geofence_caches_active_stores_and_invalidates_on_save(self):
        cache.delete(GEOFENCE_CACHE_KEY)
        store, zone, dist = find_store_and_zone_for_point(22.5726, 88.3639)
        self.assertIsNotNone(store)
        self.assertEqual(store.id, self.store.id)
        self.assertIsNotNone(zone)
        self.assertEqual(dist, 0.0)
        self.assertIsNotNone(cache.get(GEOFENCE_CACHE_KEY))

        # Cached path should not hit Store/DeliveryZone ORM queries
        with self.assertNumQueries(0):
            s2, z2, _ = find_store_and_zone_for_point(22.5726, 88.3639)
            self.assertEqual(s2.id, self.store.id)
            self.assertEqual(z2.id, self.zone.id)

        # Updating store should invalidate geofence cache via signal
        self.store.name = 'Perf Store Updated'
        self.store.save()
        self.assertIsNone(cache.get(GEOFENCE_CACHE_KEY))

    def test_default_store_qr_payload_is_cached_and_invalidated(self):
        payload = get_default_store_qr_payload(self.store.id)
        self.assertEqual(payload['payee_vpa'], 'perf@upi')
        self.assertIn('perf@upi', payload['upi_url'])

        with self.assertNumQueries(0):
            cached_payload = get_default_store_qr_payload(self.store.id)
            self.assertEqual(cached_payload, payload)

        self.store.upi_id = 'newperf@upi'
        self.store.save()
        self.assertIsNone(cache.get(f'pos_default_qr_payload_{self.store.id}'))

        refreshed = get_default_store_qr_payload(self.store.id)
        self.assertEqual(refreshed['payee_vpa'], 'newperf@upi')
        self.assertIn('newperf@upi', refreshed['upi_url'])

    def test_sync_rider_locations_uses_batch_get_many(self):
        rider_user = User.objects.create_user(
            phone='9998887702',
            email='perf_rider@exidash.test',
            password='pass1234',
            role='RIDER',
            store=self.store,
        )
        rider = RiderProfile.objects.create(user=rider_user, is_online=True)
        cache.set(f'rider_loc_{rider_user.id}', {'lat': '22.573100', 'lng': '88.364200'}, timeout=60)

        updated = sync_rider_locations_to_db_task()
        self.assertEqual(updated, 1)
        rider.refresh_from_db()
        self.assertEqual(rider.current_latitude, Decimal('22.573100'))
        self.assertEqual(rider.current_longitude, Decimal('88.364200'))

    def test_vendor_daily_sales_digest_sql_aggregation(self):
        vendor = Vendor.objects.create(
            name='Perf Vendor',
            phone='9998887703',
            vendor_type='CONSIGNMENT_PARTNER',
            is_active=True,
        )
        customer = User.objects.create_user(
            phone='9998887704',
            email='perf_cust@exidash.test',
            password='pass1234',
            role='CUSTOMER',
        )
        order = Order.objects.create(
            user=customer,
            store=self.store,
            order_id='PERF-ORD-1',
            total_amount=Decimal('96.00'),
            payment_method='COD',
            status='DELIVERED',
        )
        OrderItem.objects.create(
            order=order,
            product=self.p1,
            product_name=self.p1.name,
            quantity=2,
            price=Decimal('48.00'),
            vendor=vendor,
            vendor_payout=Decimal('80.00'),
        )

        today_str = timezone.localtime(timezone.now()).date().isoformat()
        with patch('core.utils.notifications.send_sms_message_sync', return_value=True) as mock_sms:
            sent = send_daily_vendor_sales_digest_task(today_str)
            self.assertEqual(sent, 1)
            mock_sms.assert_called_once()
            phone_arg, msg_arg = mock_sms.call_args[0]
            self.assertEqual(phone_arg, '9998887703')
            self.assertIn('Total Units Sold: 2', msg_arg)
            self.assertIn('80.00', msg_arg)

    def test_find_product_by_barcode_batched(self):
        found = find_product_by_barcode('8901112223334')
        self.assertIsNotNone(found)
        self.assertEqual(found.id, self.p1.id)

        found_sku = find_product_by_barcode('perf-bread-1')
        self.assertIsNotNone(found_sku)
        self.assertEqual(found_sku.id, self.p2.id)

        self.assertIsNone(find_product_by_barcode('0000000000000'))

    def test_admin_pricing_summary_aggregate(self):
        self.client.force_authenticate(user=self.admin)
        res = self.client.get(f'/api/admin/pricing/summary/?store_id={self.store.id}')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual(res.data, {'total': 3, 'oos': 1, 'low': 1, 'in_stock': 1})
