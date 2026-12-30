from decimal import Decimal
from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APITestCase

from catalog.models import Category, Brand, Product, StoreProduct
from inventory.models import Inventory, InventoryBatch
from orders.models import Order, OrderPayment, PickTask
from users.models import Address, CustomerWallet, WalletTransaction
from users.wallet_service import credit_wallet, debit_wallet, WalletError
from warehouse.models import Store, Zone, Rack, Shelf, Bin

User = get_user_model()


class CustomerWalletTests(APITestCase):
    def setUp(self):
        self.store = Store.objects.create(
            name='Wallet Test Store',
            address='12 Wallet Lane',
            short_code='WTS',
            latitude=Decimal('22.572600'),
            longitude=Decimal('88.363900'),
            delivery_radius_km=Decimal('10.00'),
            delivery_status='OPEN',
            is_active=True,
            handling_fee=Decimal('5.00'),
        )
        zone = Zone.objects.create(store=self.store, name='Main', code='MN')
        rack = Rack.objects.create(zone=zone, rack_number=1)
        shelf = Shelf.objects.create(rack=rack, shelf_code='S1', level=1)
        self.bin = Bin.objects.create(shelf=shelf, bin_number=1)

        self.admin = User.objects.create_user(
            phone='9888000001',
            email='wallet_admin@exidash.test',
            password='pass1234',
            role='ADMIN',
            name='Wallet Admin',
            is_staff=True,
            is_superuser=True,
            store=self.store,
        )
        self.customer = User.objects.create_user(
            phone='9888000002',
            email='wallet_cust@exidash.test',
            password='pass1234',
            role='CUSTOMER',
            name='Wallet Customer',
        )
        self.address = Address.objects.create(
            user=self.customer,
            type='HOME',
            name='Wallet Customer',
            phone='9888000002',
            house_no='10A',
            street='Market Street',
            city='Kolkata',
            pincode='700001',
            latitude=Decimal('22.572600'),
            longitude=Decimal('88.363900'),
            nearest_store=self.store,
            is_default=True,
        )

        cat = Category.objects.create(name='Grocery WT')
        brand = Brand.objects.create(name='ExiBrand WT')
        self.product = Product.objects.create(
            name='Premium Rice 1kg',
            sku='WT-RICE-01',
            barcode='8909991112223',
            mrp=Decimal('100.00'),
            net_quantity=Decimal('1.000'),
            unit='kg',
            category=cat,
            brand=brand,
            sku_status='LIVE',
            is_active=True,
        )
        StoreProduct.objects.create(
            store=self.store,
            product=self.product,
            price=Decimal('90.00'),
            is_active=True,
        )
        batch = InventoryBatch.objects.create(
            product=self.product,
            batch_number='B-WT-01',
            purchase_price=Decimal('70.00'),
            mrp=Decimal('100.00'),
        )
        Inventory.objects.create(
            store=self.store,
            product=self.product,
            bin=self.bin,
            batch=batch,
            on_hand=Decimal('50.000'),
            reserved=Decimal('0.000'),
            quarantined=Decimal('0.000'),
        )

    def test_topup_initiate_verify_and_replay_protection(self):
        self.client.force_authenticate(user=self.customer)

        res = self.client.get('/api/auth/wallet/')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual(Decimal(str(res.data['balance'])), Decimal('0.00'))

        bad_init = self.client.post('/api/auth/wallet/topup/initiate/', {'amount': 5}, format='json')
        self.assertEqual(bad_init.status_code, status.HTTP_400_BAD_REQUEST)

        init_res = self.client.post('/api/auth/wallet/topup/initiate/', {'amount': 500}, format='json')
        self.assertEqual(init_res.status_code, status.HTTP_201_CREATED)
        rzp_order_id = init_res.data['razorpay_order_id']

        verify_res = self.client.post(
            '/api/auth/wallet/topup/verify/',
            {
                'razorpay_order_id': rzp_order_id,
                'razorpay_payment_id': 'pay_TEST_001',
                'razorpay_signature': 'test_sig',
            },
            format='json',
        )
        self.assertEqual(verify_res.status_code, status.HTTP_200_OK)
        self.assertEqual(Decimal(str(verify_res.data['wallet']['balance'])), Decimal('500.00'))

        # Re-verifying same order is idempotent (must NOT double credit)
        reverify = self.client.post(
            '/api/auth/wallet/topup/verify/',
            {
                'razorpay_order_id': rzp_order_id,
                'razorpay_payment_id': 'pay_TEST_001',
                'razorpay_signature': 'test_sig',
            },
            format='json',
        )
        self.assertEqual(reverify.status_code, status.HTTP_200_OK)
        wallet = CustomerWallet.objects.get(user=self.customer)
        self.assertEqual(wallet.balance, Decimal('500.00'))

        # Trying to reuse pay_TEST_001 on a second topup must fail
        init2 = self.client.post('/api/auth/wallet/topup/initiate/', {'amount': 200}, format='json')
        replay = self.client.post(
            '/api/auth/wallet/topup/verify/',
            {
                'razorpay_order_id': init2.data['razorpay_order_id'],
                'razorpay_payment_id': 'pay_TEST_001',
                'razorpay_signature': 'test_sig',
            },
            format='json',
        )
        self.assertEqual(replay.status_code, status.HTTP_400_BAD_REQUEST)
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, Decimal('500.00'))

    def test_full_wallet_checkout_and_cancel_refund(self):
        credit_wallet(self.customer, Decimal('300.00'), category='CASHBACK', description='Welcome bonus')
        self.client.force_authenticate(user=self.customer)

        res = self.client.post(
            '/api/orders/',
            {
                'items': [{'product_id': self.product.id, 'quantity': 2}],
                'address_id': self.address.id,
                'payment_method': 'wallet',
                'use_wallet': True,
            },
            format='json',
        )
        self.assertEqual(res.status_code, status.HTTP_201_CREATED, res.data)
        order = Order.objects.get(pk=res.data['id'])
        self.assertEqual(order.payment_method, 'WALLET')
        self.assertEqual(order.status, 'PENDING')
        self.assertEqual(order.wallet_amount_used, order.total_amount)
        self.assertTrue(PickTask.objects.filter(order=order).exists())
        self.assertTrue(OrderPayment.objects.filter(order=order, payment_method='WALLET', amount=order.total_amount).exists())

        wallet = CustomerWallet.objects.get(user=self.customer)
        expected_remaining = Decimal('300.00') - order.total_amount
        self.assertEqual(wallet.balance, expected_remaining)

        # Cancelling order refunds full amount back into CustomerWallet
        cancel_res = self.client.post(f'/api/orders/{order.id}/cancel/', {}, format='json')
        self.assertEqual(cancel_res.status_code, status.HTTP_200_OK)
        order.refresh_from_db()
        self.assertEqual(order.status, 'CANCELLED')
        self.assertEqual(order.refund_status, 'PROCESSED')
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, Decimal('300.00'))

        # Repeating cancel does not double-refund
        cancel2 = self.client.post(f'/api/orders/{order.id}/cancel/', {}, format='json')
        self.assertEqual(cancel2.status_code, status.HTTP_400_BAD_REQUEST)
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, Decimal('300.00'))

    def test_split_wallet_plus_razorpay_checkout_and_verify(self):
        credit_wallet(self.customer, Decimal('50.00'), category='ADMIN_ADJUSTMENT', description='Partial balance')
        self.client.force_authenticate(user=self.customer)

        res = self.client.post(
            '/api/orders/',
            {
                'items': [{'product_id': self.product.id, 'quantity': 1}],
                'address_id': self.address.id,
                'payment_method': 'razorpay',
                'use_wallet': True,
            },
            format='json',
        )
        self.assertEqual(res.status_code, status.HTTP_201_CREATED, res.data)
        order = Order.objects.get(pk=res.data['id'])
        self.assertEqual(order.wallet_amount_used, Decimal('50.00'))
        self.assertEqual(order.status, 'PAYMENT_PENDING')
        expected_online = order.total_amount - Decimal('50.00')
        self.assertEqual(Decimal(str(res.data['payable_online_amount'])), expected_online)

        wallet = CustomerWallet.objects.get(user=self.customer)
        self.assertEqual(wallet.balance, Decimal('0.00'))

        verify_res = self.client.post(
            f'/api/orders/{order.id}/verify_payment/',
            {
                'razorpay_order_id': res.data['razorpay_order_id'],
                'razorpay_payment_id': 'pay_SPLIT_RZP_01',
                'razorpay_signature': 'sig',
            },
            format='json',
        )
        self.assertEqual(verify_res.status_code, status.HTTP_200_OK)
        rzp_payment = OrderPayment.objects.get(order=order, payment_method='RAZORPAY')
        self.assertEqual(rzp_payment.amount, expected_online)

        # Cancel online order after payment -> instant full refund to wallet
        cancel_res = self.client.post(f'/api/orders/{order.id}/cancel/', {'refund_to_wallet': True}, format='json')
        self.assertEqual(cancel_res.status_code, status.HTTP_200_OK)
        order.refresh_from_db()
        self.assertEqual(order.refund_status, 'PROCESSED')
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, order.total_amount)

    def test_admin_adjust_freeze_and_accounting_liability(self):
        self.client.force_authenticate(user=self.admin)

        ensure_res = self.client.post('/api/admin/wallets/ensure_for_user/', {'user_id': self.customer.id}, format='json')
        self.assertEqual(ensure_res.status_code, status.HTTP_200_OK)
        wid = ensure_res.data['id']

        adj_res = self.client.post(
            f'/api/admin/wallets/{wid}/adjust/',
            {'tx_type': 'CREDIT', 'amount': '150.00', 'category': 'CASHBACK', 'reason': 'Festival bonus'},
            format='json',
        )
        self.assertEqual(adj_res.status_code, status.HTTP_200_OK)
        self.assertEqual(Decimal(str(adj_res.data['balance'])), Decimal('150.00'))

        # Negative balance guard on debit
        over_debit = self.client.post(
            f'/api/admin/wallets/{wid}/adjust/',
            {'tx_type': 'DEBIT', 'amount': '200.00', 'reason': 'Invalid over-debit'},
            format='json',
        )
        self.assertEqual(over_debit.status_code, status.HTTP_400_BAD_REQUEST)

        # Accounting endpoint includes customer wallet liability
        acc_res = self.client.get('/api/admin/analytics/accounting/?filter=all')
        self.assertEqual(acc_res.status_code, status.HTTP_200_OK)
        self.assertEqual(
            Decimal(str(acc_res.data['ledger']['liabilities']['customer_wallet_liability'])),
            Decimal('150.00'),
        )

        # Freeze wallet -> customer topup must fail
        freeze_res = self.client.post(f'/api/admin/wallets/{wid}/toggle_freeze/', {'reason': 'Audit hold'}, format='json')
        self.assertEqual(freeze_res.status_code, status.HTTP_200_OK)
        self.assertTrue(freeze_res.data['is_frozen'])

        self.client.force_authenticate(user=self.customer)
        frozen_topup = self.client.post('/api/auth/wallet/topup/initiate/', {'amount': 100}, format='json')
        self.assertEqual(frozen_topup.status_code, status.HTTP_403_FORBIDDEN)

        with self.assertRaises(WalletError):
            debit_wallet(self.customer, Decimal('10.00'), description='Should fail while frozen')

    def test_wallet_plus_cod_delivery_and_rider_settlement(self):
        from delivery.models import RiderProfile, Delivery
        from orders.models import Package

        credit_wallet(self.customer, Decimal('50.00'), category='ADMIN_ADJUSTMENT', description='COD split test')
        self.client.force_authenticate(user=self.customer)
        res = self.client.post(
            '/api/orders/',
            {
                'items': [{'product_id': self.product.id, 'quantity': 1}],
                'address_id': self.address.id,
                'payment_method': 'cod',
                'use_wallet': True,
            },
            format='json',
        )
        self.assertEqual(res.status_code, status.HTTP_201_CREATED, res.data)
        order = Order.objects.get(pk=res.data['id'])
        self.assertEqual(order.payment_method, 'COD')
        self.assertEqual(order.wallet_amount_used, Decimal('50.00'))
        expected_cod_due = order.total_amount - Decimal('50.00')

        rider_user = User.objects.create_user(
            phone='9888000099',
            email='wallet_rider@exidash.test',
            password='pass1234',
            role='RIDER',
            name='Wallet Rider',
            store=self.store,
        )
        rider = RiderProfile.objects.create(user=rider_user, is_online=True)
        pkg = Package.objects.create(order=order, barcode='PKG-WT-01', status='DISPATCHED')
        delivery = Delivery.objects.create(package=pkg, rider=rider, status='OUT_FOR_DELIVERY')

        # Rider app serializer must return only remaining COD cash to collect (NOT full bill)
        self.client.force_authenticate(user=rider_user)
        del_list = self.client.get('/api/delivery/deliveries/')
        self.assertEqual(del_list.status_code, status.HTTP_200_OK)
        rows = del_list.data if isinstance(del_list.data, list) else del_list.data.get('results', [])
        row = next(r for r in rows if r['id'] == delivery.id)
        self.assertEqual(Decimal(str(row['cod_amount_to_collect'])), expected_cod_due)
        self.assertEqual(Decimal(str(row['total_amount'])), expected_cod_due)
        self.assertEqual(Decimal(str(row['bill_total'])), order.total_amount)

        # Deliver order (test super OTP 1234 if needed)
        mark_res = self.client.post(f'/api/delivery/deliveries/{delivery.id}/mark_delivered/', {'otp': '1234'}, format='json')
        self.assertEqual(mark_res.status_code, status.HTTP_200_OK, mark_res.data)

        # Admin Rider COD expected & settle_cash must expect ONLY expected_cod_due
        self.client.force_authenticate(user=self.admin)
        rider_res = self.client.get(f'/api/admin/riders/{rider.id}/')
        self.assertEqual(rider_res.status_code, status.HTTP_200_OK)
        self.assertEqual(Decimal(str(rider_res.data['cod_expected_today'])), expected_cod_due)

        settle_res = self.client.post(f'/api/admin/riders/{rider.id}/settle_cash/', {'amount': str(expected_cod_due)}, format='json')
        self.assertEqual(settle_res.status_code, status.HTTP_200_OK, settle_res.data)
        self.assertEqual(Decimal(str(settle_res.data['settled_amount'])), expected_cod_due)
        self.assertEqual(Decimal(str(settle_res.data['remaining_cod_expected'])), Decimal('0.00'))
