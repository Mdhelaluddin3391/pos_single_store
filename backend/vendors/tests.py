from decimal import Decimal
from django.test import TestCase, override_settings
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient
from rest_framework import status

from vendors.models import (
    Vendor, CategoryCommissionSlab, PartnerCategoryAgreement,
    PartnerProductProposal, resolve_effective_commission
)
from catalog.models import Category, StoreProduct
from warehouse.models import Store

User = get_user_model()


class PartnerSKUProposalAndCommissionTests(TestCase):
    def setUp(self):
        self.client = APIClient()

        # Admin user
        self.admin = User.objects.create_user(
            phone='9999999999',
            password='adminpassword123',
            role='ADMIN',
            is_staff=True,
            is_superuser=True
        )

        # Store
        self.store = Store.objects.create(
            name='BR STORE',
            address='Padmapur, Dharmanagar',
            pos_display_name='BR STORE'
        )

        # Category
        self.category_snacks = Category.objects.create(name='Snacks')
        self.category_beverages = Category.objects.create(name='Beverages')

        # Vendor (Consignment Partner) + linked User
        self.partner_user = User.objects.create_user(
            phone='8787670623',
            password='PartnerPassword@123',
            role='PARTNER'
        )
        self.partner = Vendor.objects.create(
            name='Aminul Islam',
            phone='8787670623',
            user=self.partner_user,
            vendor_type='CONSIGNMENT_PARTNER',
            default_commission_percentage=Decimal('10.00'),
            is_active=True
        )

        # Category commission slab
        self.slab_snacks = CategoryCommissionSlab.objects.create(
            category=self.category_snacks,
            default_commission_percentage=Decimal('12.00'),
            is_active=True
        )

    def test_commission_hierarchy_resolution(self):
        # 1. Vendor default when no category
        rate, level = resolve_effective_commission(self.partner, category=None)
        self.assertEqual(rate, Decimal('10.00'))
        self.assertEqual(level, 'VENDOR_DEFAULT')

        # 2. Category commission slab
        rate, level = resolve_effective_commission(self.partner, category=self.category_snacks)
        self.assertEqual(rate, Decimal('12.00'))
        self.assertEqual(level, 'CATEGORY_SLAB')

        # 3. Custom negotiated override (e.g. 8% for Snacks)
        agreement = PartnerCategoryAgreement.objects.create(
            vendor=self.partner,
            category=self.category_snacks,
            custom_commission_percentage=Decimal('8.00'),
            is_active=True
        )
        rate, level = resolve_effective_commission(self.partner, category=self.category_snacks)
        self.assertEqual(rate, Decimal('8.00'))
        self.assertEqual(level, 'NEGOTIATED_OVERRIDE')

    def test_partner_barcode_lookup_endpoint(self):
        # Unauthenticated requests must be rejected
        unauth_resp = self.client.get('/api/vendors/partner-barcode-lookup/?barcode=8901491101837')
        self.assertEqual(unauth_resp.status_code, status.HTTP_401_UNAUTHORIZED)

        # Authenticated Partner lookup for verified GS1 barcode in directory (Lay's Magic Masala: 8901491101837)
        self.client.force_authenticate(user=self.partner_user)
        resp = self.client.get('/api/vendors/partner-barcode-lookup/?barcode=8901491101837')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        data = resp.json()
        self.assertTrue(data.get('found'))
        self.assertEqual(data.get('barcode'), '8901491101837')
        self.assertIn("Lay's", data.get('product_name', ''))

        # Test lookup for non-existent barcode
        resp_404 = self.client.get('/api/vendors/partner-barcode-lookup/?barcode=0000000000000')
        self.assertEqual(resp_404.status_code, status.HTTP_200_OK)
        self.assertFalse(resp_404.json().get('found'))

    def test_partner_proposal_submission_and_admin_approval_workflow(self):
        # 1. Consignment Partner submits proposal (authenticated)
        self.client.force_authenticate(user=self.partner_user)
        resp_create = self.client.post('/api/vendors/proposals/', data={
            'vendor': self.partner.id,
            'barcode': '8901491101837',
            'product_name': "Lay's India's Magic Masala Potato Chips",
            'brand_name': "Lay's",
            'category': self.category_snacks.id,
            'mrp': '20.00',
            'net_weight': '48g',
            'image_url': 'https://m.media-amazon.com/images/I/71N2-d2T2DL._SL1500_.jpg',
            'proposed_inward_quantity': 24,
            'fmcg_master_matched': True
        }, format='json')
        self.assertEqual(resp_create.status_code, status.HTTP_201_CREATED)
        proposal_id = resp_create.json()['id']

        proposal = PartnerProductProposal.objects.get(id=proposal_id)
        self.assertEqual(proposal.status, 'PENDING_REVIEW')
        self.assertEqual(proposal.proposed_inward_quantity, 24)

        # 2. Staff user approves proposal
        self.client.force_authenticate(user=self.admin)
        resp_approve = self.client.post(f'/api/vendors/proposals/{proposal_id}/approve/', format='json')
        self.assertEqual(resp_approve.status_code, status.HTTP_200_OK)

        proposal.refresh_from_db()
        self.assertEqual(proposal.status, 'APPROVED')
        self.assertIsNotNone(proposal.created_product)

        # 3. Verify Product created in store Catalog
        product = proposal.created_product
        self.assertEqual(product.barcode, '8901491101837')
        self.assertEqual(product.sku_status, 'LIVE')
        self.assertTrue(product.is_active)
        self.assertEqual(product.category, self.category_snacks)

        # Verify StoreProduct is created with 0 upfront purchase liability
        store_prod = StoreProduct.objects.filter(product=product, store=self.store).first()
        self.assertIsNotNone(store_prod)
        self.assertEqual(store_prod.purchase_price, Decimal('0.00'))

    def test_partner_proposal_rejection_workflow(self):
        # 1. Partner submits proposal
        proposal = PartnerProductProposal.objects.create(
            vendor=self.partner,
            barcode='8909999888777',
            product_name='Substandard Item',
            mrp=Decimal('50.00'),
            proposed_inward_quantity=10
        )

        # 2. Staff rejects proposal
        self.client.force_authenticate(user=self.admin)
        resp_reject = self.client.post(f'/api/vendors/proposals/{proposal.id}/reject/', data={
            'notes': 'Packaging does not meet quick-commerce shelf standards.'
        }, format='json')
        self.assertEqual(resp_reject.status_code, status.HTTP_200_OK)

        proposal.refresh_from_db()
        self.assertEqual(proposal.status, 'REJECTED')
        self.assertEqual(proposal.admin_notes, 'Packaging does not meet quick-commerce shelf standards.')


@override_settings(DEBUG=True, TEST_MODE=True)
class PartnerAuthenticationAndRegistrationTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.store = Store.objects.create(
            name='BR STORE',
            address='Padmapur, Dharmanagar',
            pos_display_name='BR STORE'
        )
        self.partner_user = User.objects.create_user(
            phone='8787670623',
            password='TestPassword@123',
            role='PARTNER'
        )
        self.partner_vendor = Vendor.objects.create(
            name='Aminul Islam',
            phone='8787670623',
            user=self.partner_user,
            vendor_type='CONSIGNMENT_PARTNER',
            default_commission_percentage=Decimal('10.00'),
            is_active=True
        )

    def test_send_and_verify_otp(self):
        # 1. Send OTP
        resp_send = self.client.post('/api/vendors/partner-portal/send-otp/', data={
            'phone': '9876543210'
        }, format='json')
        self.assertEqual(resp_send.status_code, status.HTTP_200_OK)
        self.assertTrue(resp_send.json().get('success'))

        # 2. Verify wrong OTP
        resp_bad = self.client.post('/api/vendors/partner-portal/verify-otp/', data={
            'phone': '9876543210',
            'otp': '9999'
        }, format='json')
        self.assertEqual(resp_bad.status_code, status.HTTP_400_BAD_REQUEST)

        # 3. Verify valid OTP (1234 in test environment)
        resp_good = self.client.post('/api/vendors/partner-portal/verify-otp/', data={
            'phone': '9876543210',
            'otp': '1234'
        }, format='json')
        self.assertEqual(resp_good.status_code, status.HTTP_200_OK)
        self.assertTrue(resp_good.json().get('phone_verified'))

    def test_partner_registration_flow(self):
        # Must verify phone first
        verify_resp = self.client.post('/api/vendors/partner-portal/verify-otp/', data={
            'phone': '9123456789',
            'otp': '1234'
        }, format='json')
        self.assertEqual(verify_resp.status_code, status.HTTP_200_OK)

        # Register partner
        resp_reg = self.client.post('/api/vendors/partner-portal/register/', data={
            'business_name': 'Fresh Organic Farms',
            'contact_person': 'Rahim Uddin',
            'phone': '9123456789',
            'password': 'StrongPassword@2026',
            'email': 'rahim@example.com',
            'category_specialty': ['Vegetables', 'Fruits'],
            'bank_account_no': '123456789012',
            'bank_ifsc': 'SBIN0001234',
            'bank_beneficiary_name': 'Rahim Uddin',
            'upi_id': 'rahim@upi'
        }, format='json')
        self.assertEqual(resp_reg.status_code, status.HTTP_201_CREATED)
        data = resp_reg.json()
        self.assertTrue(data.get('success'))
        self.assertIn('token', data)
        self.assertEqual(data.get('user', {}).get('role'), 'PARTNER')

        # Check DB records
        new_user = User.objects.filter(phone='9123456789').first()
        self.assertIsNotNone(new_user)
        self.assertTrue(new_user.check_password('StrongPassword@2026'))

    def test_partner_login_with_password(self):
        # 1. Correct password
        resp = self.client.post('/api/vendors/partner-portal/login/', data={
            'phone': '8787670623',
            'password': 'TestPassword@123'
        }, format='json')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        data = resp.json()
        self.assertIn('token', data)
        self.assertEqual(data.get('vendor', {}).get('name'), 'Aminul Islam')

        # 2. Invalid password
        resp_fail = self.client.post('/api/vendors/partner-portal/login/', data={
            'phone': '8787670623',
            'password': 'WrongPassword'
        }, format='json')
        self.assertEqual(resp_fail.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_partner_login_with_otp(self):
        resp = self.client.post('/api/vendors/partner-portal/login-otp/', data={
            'phone': '8787670623',
            'otp': '1234'
        }, format='json')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertIn('token', resp.json())

    def test_authenticated_dashboard_access(self):
        login_resp = self.client.post('/api/vendors/partner-portal/login/', data={
            'phone': '8787670623',
            'password': 'TestPassword@123'
        }, format='json')
        token = login_resp.json()['token']

        # Call dashboard with token
        dash_client = APIClient()
        dash_client.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')
        dash_resp = dash_client.get('/api/vendors/partner-portal/dashboard/')
        self.assertEqual(dash_resp.status_code, status.HTTP_200_OK)
        dash_data = dash_resp.json()
        self.assertEqual(dash_data.get('partner_name'), 'Aminul Islam')

