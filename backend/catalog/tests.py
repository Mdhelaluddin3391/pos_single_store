import io
import json
from decimal import Decimal
import openpyxl
from django.core.files.uploadedfile import SimpleUploadedFile
from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework import status
from rest_framework.test import APITestCase
from catalog.bulk_io import FMCG_COLUMNS, SKU_COLUMNS
from catalog.models import Product, FMCGMasterProduct, GS1MasterProduct, Category, Brand, StoreProduct
from catalog.serializers import ProductSerializer
from catalog.search_utils import build_advanced_search_query
from core.admin_serializers import AdminProductSerializer
from orders.models import Order, OrderItem
from orders.serializers import OrderItemSerializer
from warehouse.models import Store


class UniversalCatalogArchitectureTests(TestCase):
    def setUp(self):
        self.category = Category.objects.create(name='Snacks & Munchies')
        self.brand = Brand.objects.create(name='TestBrand')

    def test_fmcg_master_product_alias(self):
        """Verify FMCGMasterProduct alias works with GS1MasterProduct fields."""
        master = FMCGMasterProduct.objects.create(
            gtin='8901234567890',
            name='Official Master Biscuit 100g',
            brand_name='TestBrand',
            mrp=Decimal('20.00'),
            net_quantity=Decimal('100.00'),
            unit='g',
            fssai_license='10019011000123',
            hsn_code='190531'
        )
        self.assertEqual(master.gtin, '8901234567890')
        self.assertEqual(str(master), f'{master.gtin} - {master.name} ({master.brand_name})')

    def test_product_sku_defaults_to_barcode(self):
        """Verify SKU defaults to barcode if not explicitly provided."""
        p = Product.objects.create(
            name='Test Noodles 70g',
            barcode='890100000001',
            mrp=Decimal('14.00'),
            category=self.category
        )
        self.assertEqual(p.sku, '890100000001')

    def test_variant_group_and_label_normalization(self):
        """Verify empty strings in variant_group/variant_label are normalized to None."""
        p = Product.objects.create(
            name='Test Product Empty Variant',
            barcode='890100000002',
            mrp=Decimal('50.00'),
            category=self.category,
            variant_group='   ',
            variant_label=''
        )
        self.assertIsNone(p.variant_group)

    def test_variant_group_siblings_in_serializer(self):
        """Verify ProductSerializer returns only LIVE & active variants in the variant family."""
        p1 = Product.objects.create(
            name='Family Noodles 70g',
            barcode='890200000070',
            mrp=Decimal('14.00'),
            category=self.category,
            variant_group='family-noodles',
            variant_label='70g',
            variant_type='PACK_SIZE',
            sku_status='LIVE',
            is_active=True,
        )
        p2 = Product.objects.create(
            name='Family Noodles 140g',
            barcode='890200000140',
            mrp=Decimal('28.00'),
            category=self.category,
            variant_group='family-noodles',
            variant_label='140g',
            variant_type='PACK_SIZE',
            sku_status='LIVE',
            is_active=True,
        )
        Product.objects.create(
            name='Family Noodles 280g Draft',
            barcode='890200000280',
            mrp=Decimal('54.00'),
            category=self.category,
            variant_group='family-noodles',
            variant_label='280g',
            variant_type='PACK_SIZE',
            sku_status='DRAFT',
            is_active=False,
        )

        s = ProductSerializer(p1)
        variants = s.data.get('variants', [])
        self.assertEqual(len(variants), 2)
        variant_labels = [v['variant_label'] for v in variants]
        self.assertIn('70g', variant_labels)
        self.assertIn('140g', variant_labels)
        self.assertNotIn('280g', variant_labels)

    def test_advanced_search_matches_variant_label_and_group(self):
        """Verify search matches products by variant_label and variant_group."""
        p = Product.objects.create(
            name='Signature Tee',
            barcode='890300000001',
            mrp=Decimal('499.00'),
            category=self.category,
            variant_group='signature-tee-cotton',
            variant_label='Size XL',
            variant_type='SIZE_COLOR'
        )
        # Search by variant label
        q_label = build_advanced_search_query('Size XL')
        self.assertTrue(Product.objects.filter(id=p.id).filter(q_label).exists())

        # Search by variant group slug
        q_group = build_advanced_search_query('signature-tee-cotton')
        self.assertTrue(Product.objects.filter(id=p.id).filter(q_group).exists())

    def test_order_item_serializer_exposes_variant_data(self):
        """Verify OrderItemSerializer includes variant_label and variant_group snapshots."""
        p = Product.objects.create(
            name='Premium Jam 500g',
            barcode='890400000500',
            mrp=Decimal('120.00'),
            category=self.category,
            variant_group='kissan-mixed-fruit-jam',
            variant_label='500g'
        )
        order = Order.objects.create(total_amount=Decimal('120.00'), payment_method='UPI', address_text='Test Street')
        order_item = OrderItem.objects.create(
            order=order,
            product=p,
            product_name=p.name,
            price=p.mrp,
            quantity=1
        )
        s = OrderItemSerializer(order_item)
        self.assertEqual(s.data.get('variant_label'), '500g')
        self.assertEqual(s.data.get('variant_group'), 'kissan-mixed-fruit-jam')


def _build_xlsx_bytes(headers, rows, sheet_name='Data', include_instructions_first=False):
    wb = openpyxl.Workbook()
    if include_instructions_first:
        ws_inst = wb.active
        ws_inst.title = 'Instructions & Field Guide'
        ws_inst.append(['FIELD NAME', 'REQUIRED', 'DESCRIPTION'])
        ws = wb.create_sheet(sheet_name)
    else:
        ws = wb.active
        ws.title = sheet_name
    ws.append(headers)
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf.read()


class BulkAndCatalogHardeningTests(APITestCase):
    def setUp(self):
        User = get_user_model()
        self.store = Store.objects.create(
            name='Test Darkstore',
            address='123 Main Street',
            short_code='TD1',
            is_active=True,
        )
        self.admin_user = User.objects.create_user(
            phone='9999900001',
            email='catalog_admin@exidash.test',
            password='pass1234',
            role='ADMIN',
            is_staff=True,
            is_superuser=True,
            store=self.store,
        )
        self.client.force_authenticate(user=self.admin_user)
        self.cat_butter_milk = Category.objects.create(name='Butter Milk')
        self.cat_milk = Category.objects.create(name='Milk')
        self.cat_dairy = Category.objects.create(name='Dairy & Eggs')

    def test_fmcg_template_export_and_import_with_auto_sku(self):
        # 1. Template download check (26 symmetrical columns)
        tpl_res = self.client.get('/api/admin/fmcg-master/bulk_import/template/')
        self.assertEqual(tpl_res.status_code, status.HTTP_200_OK)
        wb = openpyxl.load_workbook(io.BytesIO(tpl_res.content))
        self.assertIn('FMCGMaster', wb.sheetnames)
        self.assertIn('Instructions & Field Guide', wb.sheetnames)
        headers = [cell.value for cell in wb['FMCGMaster'][1]]
        self.assertEqual(headers, FMCG_COLUMNS)
        self.assertEqual(len(headers), 26)

        # 2. Import XLSX with Instructions tab placed FIRST (auto-SKU & auto-Category remain strictly DISABLED)
        row_dict = {col: '' for col in FMCG_COLUMNS}
        row_dict.update({
            'gtin': '8901491101837',
            'name': 'Lays Classic Salted Chips',
            'brand_name': 'Lays',
            'category_name': 'Snacks',
            'gs1_category': 'Snacks & Savouries',
            'gs1_subcategory': 'Potato Chips',
            'manufacturer': 'PepsiCo India Holdings Pvt Ltd',
            'packaging_type': 'Pillow Pouch',
            'mrp': '20.00',
            'net_quantity': '50',
            'unit': 'g',
            'is_veg': 'TRUE',
            'is_food': 'TRUE',
            'fssai_license': '10014064000435',
            'hsn_code': '200520',
            'country_of_origin': 'India',
            'shelf_life_value': '6',
            'shelf_life_unit': 'months',
            'description': 'Crisp classic salted potato chips.',
            'ingredients': 'Potatoes, Edible Vegetable Oil, Iodised Salt',
            'source_verification_status': 'UNVERIFIED',
            'source': 'MANUAL_ENTRY',
        })
        xlsx_bytes = _build_xlsx_bytes(
            FMCG_COLUMNS,
            [[row_dict[c] for c in FMCG_COLUMNS]],
            sheet_name='FMCG Master',
            include_instructions_first=True,
        )
        upload = SimpleUploadedFile(
            'fmcg_upload.xlsx',
            xlsx_bytes,
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        imp_res = self.client.post(
            '/api/admin/fmcg-master/bulk_import/',
            {'file': upload, 'auto_create_sku': 'true'},
            format='multipart',
        )
        self.assertEqual(imp_res.status_code, status.HTTP_200_OK)
        self.assertEqual(imp_res.data['created'], 1)
        self.assertEqual(imp_res.data['skus_created'], 0)
        self.assertTrue(imp_res.data.get('auto_sku_disabled'))
        self.assertEqual(imp_res.data['skipped'], 0)
        self.assertFalse(Product.objects.filter(barcode='8901491101837').exists())
        self.assertFalse(Category.objects.filter(name='Snacks').exists())

        master = GS1MasterProduct.objects.get(gtin='8901491101837')
        self.assertEqual(master.manufacturer, 'PepsiCo India Holdings Pvt Ltd')
        self.assertEqual(master.gs1_category, 'Snacks & Savouries')
        self.assertEqual(master.gs1_subcategory, 'Potato Chips')

        # 3. Partial CSV update (only gtin + mrp) preserves existing manufacturer & ingredients
        csv_upload = SimpleUploadedFile(
            'fmcg_partial.csv',
            b'gtin,mrp\n8901491101837,25.00\n',
            content_type='text/csv',
        )
        partial_res = self.client.post('/api/admin/fmcg-master/bulk_import/', {'file': csv_upload}, format='multipart')
        self.assertEqual(partial_res.status_code, status.HTTP_200_OK)
        self.assertEqual(partial_res.data['updated'], 1)
        master.refresh_from_db()
        self.assertEqual(master.mrp, Decimal('25.00'))
        self.assertEqual(master.manufacturer, 'PepsiCo India Holdings Pvt Ltd')
        self.assertEqual(master.fssai_license, '10014064000435')

        # 4. Symmetrical export
        exp_res = self.client.get('/api/admin/fmcg-master/bulk_import/export/')
        self.assertEqual(exp_res.status_code, status.HTTP_200_OK)
        exp_wb = openpyxl.load_workbook(io.BytesIO(exp_res.content))
        exp_headers = [cell.value for cell in exp_wb['FMCGMaster'][1]]
        self.assertEqual(exp_headers, FMCG_COLUMNS)

        # 5. Legacy .xls rejection -> 400
        xls_upload = SimpleUploadedFile('legacy.xls', b'fakexls', content_type='application/vnd.ms-excel')
        xls_res = self.client.post('/api/admin/fmcg-master/bulk_import/', {'file': xls_upload}, format='multipart')
        self.assertEqual(xls_res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('.xls', xls_res.data['error'])

    def test_sku_template_partial_update_variants_and_export(self):
        # 1. Template download check (56 symmetrical columns + Valid Store Categories tab)
        tpl_res = self.client.get('/api/admin/catalog/bulk_import/template/')
        self.assertEqual(tpl_res.status_code, status.HTTP_200_OK)
        wb = openpyxl.load_workbook(io.BytesIO(tpl_res.content))
        self.assertIn('Valid Store Categories', wb.sheetnames)
        headers = [cell.value for cell in wb['Products'][1]]
        self.assertEqual(headers, SKU_COLUMNS)
        self.assertEqual(len(headers), 56)

        # 2. Import rows testing:
        #    - Exact iexact category match ('Milk' matches cat_milk, NOT 'Butter Milk')
        #    - '20...' barcode with is_loose_item=FALSE stays FALSE
        #    - Structured nutrition_facts, variant_attributes, custom_highlights (even with ';')
        #    - Parent + child + substitute linking across passes + retail fields
        sub_row = {col: '' for col in SKU_COLUMNS}
        sub_row.update({
            'barcode': '2000000000999',
            'sku': 'ALT-MILK-500',
            'name': 'Toned Fresh Milk 500ml',
            'category_name': 'Milk',
            'brand_name': 'Amul',
            'mrp': '28.00',
            'net_quantity': '500',
            'unit': 'ml',
            'is_veg': 'TRUE',
            'is_food': 'TRUE',
            'is_loose_item': 'FALSE',
            'is_active': 'TRUE',
            'temperature_zone': 'CHILLED',
            'policy_type': 'NON_RETURNABLE',
            'sku_status': 'LIVE',
            'gst_rate': '0.00',
        })

        main_row = {col: '' for col in SKU_COLUMNS}
        main_row.update({
            'barcode': '8901262010016',
            'sku': 'AMUL-GOLD-1L',
            'name': 'Amul Gold Full Cream Milk 1L',
            'category_name': 'milk',
            'department': 'Dairy & Breakfast',
            'tags': 'fresh, full-cream',
            'is_featured': 'TRUE',
            'purchase_price': '58.00',
            'selling_price': '64.00',
            'stock_unit': 'pack',
            'reorder_level': '12',
            'brand_name': 'Amul',
            'mrp': '66.00',
            'net_quantity': '1',
            'unit': 'L',
            'is_veg': 'TRUE',
            'is_food': 'TRUE',
            'is_loose_item': 'FALSE',
            'is_recommended': 'TRUE',
            'is_active': 'FALSE',
            'sku_status': 'VERIFIED',
            'temperature_zone': 'CHILLED',
            'policy_type': 'REPLACEMENT_ONLY',
            'return_window_days': '1',
            'max_order_quantity': '4',
            'gst_rate': '5.00',
            'allergens': 'Contains Milk solids',
            'nutrition_facts': json.dumps({'energy_kcal': 87, 'protein': '3.1g'}),
            'variant_group': 'amul-gold-milk',
            'variant_label': '1 L',
            'variant_type': 'PACK_SIZE',
            'variant_attributes': json.dumps({'fat': '6%', 'pack': 'Tetra'}),
            'substitute_barcodes': '2000000000999',
            'highlight_ingredients': 'Pasteurized Full Cream Milk',
            'highlight_flavor': 'Classic',
            'custom_highlights': json.dumps({'note': 'Boil before use; store cold'}),
        })

        loose_parent_row = {col: '' for col in SKU_COLUMNS}
        loose_parent_row.update({
            'barcode': '2000000000123',
            'name': 'Fresh Organic Tomato',
            'category_name': 'Dairy & Eggs',
            'mrp': '80.00',
            'net_quantity': '1',
            'unit': 'kg',
            'is_veg': 'TRUE',
            'is_food': 'TRUE',
            'is_loose_item': 'TRUE',
            'sku_status': 'LIVE',
            'is_active': 'TRUE',
        })

        bad_row = {col: '' for col in SKU_COLUMNS}
        bad_row.update({
            'barcode': '8909999999999',
            'name': 'Broken Numeric Item',
            'category_name': 'Dairy & Eggs',
            'mrp': 'NOT_A_NUMBER',
            'net_quantity': '100',
            'unit': 'g',
        })

        rows = [
            [sub_row[c] for c in SKU_COLUMNS],
            [main_row[c] for c in SKU_COLUMNS],
            [loose_parent_row[c] for c in SKU_COLUMNS],
            [bad_row[c] for c in SKU_COLUMNS],
        ]
        xlsx_bytes = _build_xlsx_bytes(SKU_COLUMNS, rows, sheet_name='Products')
        upload = SimpleUploadedFile(
            'sku_upload.xlsx',
            xlsx_bytes,
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        res = self.client.post('/api/admin/catalog/bulk_import/', {'file': upload}, format='multipart')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual(res.data['created'], 3)
        self.assertEqual(res.data['skipped'], 1)
        self.assertEqual(res.data['errors'][0]['barcode'], '8909999999999')

        sub_prod = Product.objects.get(barcode='2000000000999')
        self.assertFalse(sub_prod.is_loose_item)
        self.assertNotEqual(sub_prod.category_id, self.cat_butter_milk.id)
        self.assertEqual(sub_prod.category.name, 'Milk')
        self.assertEqual(sub_prod.sku_status, 'LIVE')
        self.assertTrue(sub_prod.is_active)

        main_prod = Product.objects.get(barcode='8901262010016')
        self.assertEqual(main_prod.temperature_zone, 'CHILLED')
        self.assertEqual(main_prod.policy_type, 'REPLACEMENT_ONLY')
        self.assertEqual(main_prod.return_window_days, 1)
        self.assertEqual(main_prod.max_order_quantity, 4)
        self.assertEqual(main_prod.sku_status, 'VERIFIED')
        self.assertFalse(main_prod.is_active)
        self.assertEqual(main_prod.department, 'Dairy & Breakfast')
        self.assertEqual(main_prod.tags, ['fresh', 'full-cream'])
        self.assertTrue(main_prod.is_featured)
        self.assertEqual(main_prod.nutrition_facts, {'energy_kcal': 87, 'protein': '3.1g'})
        self.assertEqual(main_prod.variant_attributes, {'fat': '6%', 'pack': 'Tetra'})
        self.assertEqual(main_prod.highlights.get('note'), 'Boil before use; store cold')
        self.assertTrue(main_prod.substitutes.filter(id=sub_prod.id).exists())

        sp_main = StoreProduct.objects.get(store=self.store, product=main_prod)
        self.assertEqual(sp_main.purchase_price, Decimal('58.00'))
        self.assertEqual(sp_main.price, Decimal('64.00'))
        self.assertEqual(sp_main.stock_unit, 'pack')
        self.assertEqual(sp_main.reorder_level, 12)

        # Verify loose parent auto-generated StoreProduct & weight-ratio child variants inheriting LIVE
        loose_parent = Product.objects.get(barcode='2000000000123')
        children = Product.objects.filter(parent_product=loose_parent)
        self.assertEqual(children.count(), 5)
        half_kg = children.get(net_quantity=Decimal('500.00'), unit='g')
        self.assertEqual(half_kg.mrp, Decimal('40.00'))
        self.assertEqual(half_kg.sku_status, 'LIVE')
        self.assertTrue(StoreProduct.objects.filter(store=self.store, product=half_kg).exists())

        # 3. Partial CSV update only touches mrp, preserving all highlights/compliance/brand
        partial_csv = SimpleUploadedFile(
            'sku_partial.csv',
            b'barcode,mrp\n8901262010016,68.00\n',
            content_type='text/csv',
        )
        p_res = self.client.post('/api/admin/catalog/bulk_import/', {'file': partial_csv}, format='multipart')
        self.assertEqual(p_res.status_code, status.HTTP_200_OK)
        self.assertEqual(p_res.data['updated'], 1)
        main_prod.refresh_from_db()
        self.assertEqual(main_prod.mrp, Decimal('68.00'))
        self.assertEqual(main_prod.temperature_zone, 'CHILLED')
        self.assertEqual(main_prod.max_order_quantity, 4)
        self.assertEqual(main_prod.highlights.get('ingredients'), 'Pasteurized Full Cream Milk')
        self.assertEqual(main_prod.highlights.get('note'), 'Boil before use; store cold')

        # 4. Symmetrical SKU Export
        exp_res = self.client.get('/api/admin/catalog/bulk_import/export/')
        self.assertEqual(exp_res.status_code, status.HTTP_200_OK)
        exp_wb = openpyxl.load_workbook(io.BytesIO(exp_res.content))
        exp_headers = [cell.value for cell in exp_wb['Products'][1]]
        self.assertEqual(exp_headers, SKU_COLUMNS)

        # 5. Serializer checks: is_parent flag in variants & clearing max_order_quantity via PATCH ''
        ser = AdminProductSerializer(loose_parent)
        self.assertTrue(any(v.get('is_parent') is False for v in ser.data['variants']))
        non_loose_parent = Product.objects.create(
            name='Dal 1kg',
            barcode='890555000111',
            mrp=Decimal('140.00'),
            net_quantity=Decimal('1'),
            unit='kg',
            is_loose_item=True,
            category=self.cat_dairy,
        )
        Product.objects.create(
            name='Dal 500g',
            barcode='890555000112',
            parent_product=non_loose_parent,
            mrp=Decimal('70.00'),
            net_quantity=Decimal('500'),
            unit='g',
            is_loose_item=True,
            category=self.cat_dairy,
        )
        ser_fallback = AdminProductSerializer(non_loose_parent)
        self.assertEqual([v['is_parent'] for v in ser_fallback.data['variants']], [False, True])

        patch_res = self.client.patch(
            f'/api/admin/products/{main_prod.id}/',
            {'max_order_quantity': ''},
            format='multipart',
        )
        self.assertEqual(patch_res.status_code, status.HTTP_200_OK)
        main_prod.refresh_from_db()
        self.assertIsNone(main_prod.max_order_quantity)

    def test_fmcg_create_sku_and_sync_from_fmcg(self):
        master = GS1MasterProduct.objects.create(
            gtin='8907778889991',
            name='Heritage Pure Ghee 500ml',
            brand_name='Heritage',
            category_name='Dairy & Eggs',
            gs1_category='Dairy Oils & Fats',
            manufacturer='Heritage Foods Ltd',
            mrp=Decimal('320.00'),
            net_quantity=Decimal('500.00'),
            unit='ml',
            is_veg=True,
            is_food=True,
            fssai_license='10012042000111',
            hsn_code='040590',
            ingredients='Milk Fat',
            source='GS1_DATAKART',
        )
        # 1. Blind create-sku without manual Store Category MUST fail (auto-SKU creation disabled)
        blind_res = self.client.post(f'/api/admin/fmcg-master/{master.id}/create-sku/')
        self.assertEqual(blind_res.status_code, status.HTTP_400_BAD_REQUEST)

        # 2. Explicit manual Store Category creates a DRAFT SKU linked to FMCG Master
        res = self.client.post(
            f'/api/admin/fmcg-master/{master.id}/create-sku/',
            {'category_id': self.cat_dairy.id},
            format='json',
        )
        self.assertEqual(res.status_code, status.HTTP_201_CREATED)
        sku = Product.objects.get(barcode='8907778889991')
        self.assertEqual(sku.gs1_record_id, master.id)
        self.assertEqual(sku.sku_status, 'DRAFT')
        self.assertFalse(sku.is_active)
        self.assertEqual(sku.highlights.get('manufacturer'), 'Heritage Foods Ltd')
        self.assertEqual(sku.highlights.get('ingredients'), 'Milk Fat')
        self.assertEqual(sku.highlights.get('dietary_preference'), 'Veg')

        # Duplicate standalone SKU from same FMCG Master is blocked
        dup_res = self.client.post(
            f'/api/admin/fmcg-master/{master.id}/create-sku/',
            {'category_id': self.cat_dairy.id},
            format='json',
        )
        self.assertEqual(dup_res.status_code, status.HTTP_409_CONFLICT)

        # 3. Update master & sync back to SKU via product sync-from-fmcg endpoint
        master.ingredients = 'Pure Clarified Butterfat (Milk)'
        master.fssai_license = '10012042000999'
        master.save()
        sync_res = self.client.post(f'/api/admin/products/{sku.id}/sync-from-fmcg/')
        self.assertEqual(sync_res.status_code, status.HTTP_200_OK)
        sku.refresh_from_db()
        self.assertEqual(sku.fssai_license, '10012042000999')
        self.assertEqual(sku.highlights.get('ingredients'), 'Pure Clarified Butterfat (Milk)')

        # 4. Serializer validation rejects malformed JSON dict strings
        bad_patch = self.client.patch(
            f'/api/admin/products/{sku.id}/',
            {'nutrition_facts': '{not_valid_json'},
            format='multipart',
        )
        self.assertEqual(bad_patch.status_code, status.HTTP_400_BAD_REQUEST)


from unittest import mock
from django.test import override_settings
from catalog.models import FMCGProductSection, FMCGSourceRecord, Collection, Brand
from catalog.gs1_providers import (
    DataKartGS1Adapter,
    SampleFixtureGS1Adapter,
    GS1ConfigurationError,
    resolve_gs1_provider,
)
from orders.models import Cart, CartItem


class GS1AdapterAndFMCGMastersTests(APITestCase):
    def setUp(self):
        User = get_user_model()
        self.store = Store.objects.create(
            name='Test Adapter Store',
            address='42 Market Road',
            short_code='TAS',
            is_active=True,
        )
        self.admin_user = User.objects.create_user(
            phone='9999900010',
            email='gs1_admin@exidash.test',
            password='pass1234',
            role='ADMIN',
            is_staff=True,
            is_superuser=True,
            store=self.store,
        )
        self.client.force_authenticate(user=self.admin_user)

    def test_sample_fixture_adapters_preserve_category_specific_dynamic_sections(self):
        adapter = SampleFixtureGS1Adapter()
        food = adapter.fetch_by_gtin('8909350054898')
        pharma = adapter.fetch_by_gtin('8906045122269')
        apparel = adapter.fetch_by_gtin('8906214660530')

        self.assertEqual(food['gs1_category'], 'Food / Beverage / Tobacco')
        self.assertTrue(food['is_food'])
        self.assertTrue(food['ingredients'])
        food_sec_keys = {s['section_key'] for s in food['sections']}
        self.assertIn('nutritional_information', food_sec_keys)
        self.assertIn('regulatory_information', food_sec_keys)

        self.assertEqual(pharma['gs1_category'], 'Healthcare / Pharmaceuticals')
        self.assertIs(pharma['is_food'], False)
        self.assertIsNone(pharma['is_veg'])
        pharma_sec_keys = {s['section_key'] for s in pharma['sections']}
        self.assertIn('pharmaceutical_specifications', pharma_sec_keys)
        self.assertNotIn('nutritional_information', pharma_sec_keys)

        self.assertEqual(apparel['gs1_category'], 'Clothing / Apparel')
        self.assertIs(apparel['is_food'], False)
        self.assertIsNone(apparel['is_veg'])
        self.assertIsNone(apparel['mrp'])
        apparel_sec_keys = {s['section_key'] for s in apparel['sections']}
        self.assertIn('apparel_specifications', apparel_sec_keys)
        self.assertNotIn('nutritional_information', apparel_sec_keys)
        self.assertFalse(apparel.get('ingredients'))

    @override_settings(GS1_PROVIDER_MODE='datakart', GS1_API_BASE_URL='', GS1_API_KEY='')
    def test_datakart_missing_credentials_raises_configuration_error(self):
        with self.assertRaises(GS1ConfigurationError):
            resolve_gs1_provider('datakart')
        adapter = DataKartGS1Adapter()
        self.assertFalse(adapter.is_configured())
        with self.assertRaises(GS1ConfigurationError):
            adapter.fetch_by_gtin('8901491101837')

        status_res = self.client.get('/api/admin/fmcg/provider-status/')
        self.assertEqual(status_res.status_code, status.HTTP_200_OK)
        self.assertFalse(status_res.data['configured'])

    @override_settings(GS1_PROVIDER_MODE='datakart', GS1_API_BASE_URL='https://api.example.gs1.test/products', GS1_API_KEY='secret-key')
    @mock.patch('catalog.gs1_providers.requests.get')
    def test_datakart_http_retry_and_unknown_attributes_preserved(self, mock_get):
        resp_503 = mock.Mock(status_code=503)
        resp_200 = mock.Mock(
            status_code=200,
            json=lambda: {
                'gtin': '8901234567890',
                'productName': 'Ayurvedic Herbal Syrup 200ml',
                'brandName': 'VaidyaCare',
                'gpcCategory': 'Health & Wellness / Ayurveda',
                'mrp': '145.00',
                'custom_dosage_form': 'Oral Liquid',
                'custom_warranty_code': 'AYU-2026',
                'sections': [
                    {
                        'section_key': 'pharma_composition',
                        'section_name': 'Composition & Dosage',
                        'section_order': 3,
                        'section_data': {
                            'Composition': 'Ashwagandha 500mg, Tulsi 250mg',
                            'Dosage Form': 'Oral Liquid',
                        },
                    }
                ],
            },
        )
        mock_get.side_effect = [resp_503, resp_200]

        with mock.patch('catalog.gs1_providers.time.sleep'):
            imp_res = self.client.post(
                '/api/admin/fmcg/import/',
                {'gtin': '8901234567890'},
                format='json',
            )

        self.assertEqual(imp_res.status_code, status.HTTP_201_CREATED)
        master = GS1MasterProduct.objects.get(gtin='8901234567890')
        self.assertEqual(master.source, 'GS1_DATAKART')
        self.assertEqual(master.gs1_category, 'Health & Wellness / Ayurveda')
        self.assertIsNone(master.is_veg)  # Missing field MUST stay missing (not fabricated)
        self.assertEqual(Category.objects.count(), 0)
        self.assertEqual(Product.objects.count(), 0)
        pharma_sec = FMCGProductSection.objects.get(fmcg_product=master, section_key='pharma_composition')
        self.assertEqual(pharma_sec.section_data['Dosage Form'], 'Oral Liquid')
        other_sec = master.sections.filter(section_key='other_information').first()
        self.assertIsNotNone(other_sec)
        self.assertEqual(other_sec.section_data.get('custom_warranty_code'), 'AYU-2026')

    @override_settings(GS1_PROVIDER_MODE='sample_fixture', GS1_ENABLE_SAMPLE_FIXTURES=True)
    def test_fetch_preview_import_history_and_manual_conflict_protection(self):
        cat_before = Category.objects.count()
        prod_before = Product.objects.count()

        # 1. Fetch GS1 Preview (no DB mutation yet)
        prev_res = self.client.post('/api/admin/fmcg/fetch-gs1/', {'gtin': '8909350054898'}, format='json')
        self.assertEqual(prev_res.status_code, status.HTTP_200_OK)
        self.assertFalse(prev_res.data['already_exists'])
        self.assertEqual(GS1MasterProduct.objects.filter(gtin='8909350054898').count(), 0)

        # 2. Import into FMCG Master (creates sections + Source Record #1, zero SKU/Category creation)
        imp_res = self.client.post('/api/admin/fmcg/import/', {'gtin': '8909350054898'}, format='json')
        self.assertEqual(imp_res.status_code, status.HTTP_201_CREATED)
        master_id = imp_res.data['master']['id']
        self.assertEqual(Category.objects.count(), cat_before)
        self.assertEqual(Product.objects.count(), prod_before)
        self.assertEqual(FMCGSourceRecord.objects.filter(fmcg_product_id=master_id).count(), 1)

        # 3. Duplicate preview detects existing record
        dup_prev = self.client.post('/api/admin/fmcg/fetch-gs1/', {'gtin': '8909350054898'}, format='json')
        self.assertEqual(dup_prev.status_code, status.HTTP_200_OK)
        self.assertTrue(dup_prev.data['already_exists'])
        self.assertEqual(dup_prev.data['existing_id'], master_id)

        # 4. Manual edit locks MRP & adds custom section as MANUAL
        patch_res = self.client.patch(
            f'/api/admin/fmcg/{master_id}/',
            {'mrp': '99.00', 'description': 'Manually curated master notes'},
            format='json',
        )
        self.assertEqual(patch_res.status_code, status.HTTP_200_OK)
        master = GS1MasterProduct.objects.get(id=master_id)
        self.assertEqual(master.field_sources.get('mrp'), 'MANUAL')
        self.assertEqual(master.field_sources.get('description'), 'MANUAL')

        sec_res = self.client.patch(
            f'/api/admin/fmcg/{master_id}/sections/',
            {
                'sections': [
                    {
                        'section_key': 'qa_notes',
                        'section_name': 'QA Notes',
                        'section_order': 9,
                        'section_data': {'Batch Sampled': 'Yes'},
                    }
                ]
            },
            format='json',
        )
        self.assertEqual(sec_res.status_code, status.HTTP_200_OK)
        qa_sec = FMCGProductSection.objects.get(fmcg_product=master, section_key='qa_notes')
        self.assertEqual(qa_sec.data_source, 'MANUAL')

        # 5. Re-import WITHOUT overwrite preserves MANUAL edits & appends Source Record #2
        reimp_res = self.client.post('/api/admin/fmcg/import/', {'gtin': '8909350054898'}, format='json')
        self.assertEqual(reimp_res.status_code, status.HTTP_200_OK)
        master.refresh_from_db()
        self.assertEqual(master.mrp, Decimal('99.00'))
        self.assertEqual(master.description, 'Manually curated master notes')
        self.assertEqual(FMCGSourceRecord.objects.filter(fmcg_product_id=master_id).count(), 2)

        hist_res = self.client.get(f'/api/admin/fmcg/{master_id}/history/')
        self.assertEqual(hist_res.status_code, status.HTTP_200_OK)
        self.assertEqual(len(hist_res.data), 2)
        latest_record_id = hist_res.data[0]['id']

        # 6. Accept GS1 diff for 'mrp' only overwrites 'mrp' while preserving manual 'description'
        diff_res = self.client.post(
            f'/api/admin/fmcg/{master_id}/accept-diff/',
            {'source_record_id': latest_record_id, 'field_keys': ['mrp']},
            format='json',
        )
        self.assertEqual(diff_res.status_code, status.HTTP_200_OK)
        master.refresh_from_db()
        self.assertNotEqual(master.mrp, Decimal('99.00'))
        self.assertEqual(master.description, 'Manually curated master notes')


class SKUGovernanceWorkflowAndRBACTests(APITestCase):
    def setUp(self):
        User = get_user_model()
        self.store = Store.objects.create(
            name='Governance Store',
            address='99 Ops Lane',
            short_code='GOV',
            is_active=True,
        )
        self.category = Category.objects.create(name='Chocolates & Sweets')
        self.manager = User.objects.create_user(
            phone='9999900021',
            email='manager@exidash.test',
            password='pass1234',
            role='MANAGER',
            is_staff=True,
            is_superuser=False,
            store=self.store,
        )
        self.ceo = User.objects.create_user(
            phone='9999900022',
            email='ceo@exidash.test',
            password='pass1234',
            role='CEO',
            is_staff=True,
            is_superuser=False,
            store=self.store,
        )
        self.admin = User.objects.create_user(
            phone='9999900023',
            email='admin_gov@exidash.test',
            password='pass1234',
            role='ADMIN',
            is_staff=True,
            is_superuser=True,
            store=self.store,
        )
        self.fmcg = GS1MasterProduct.objects.create(
            gtin='8909350054898',
            name='Smoor Dark Chocolate 55%',
            brand_name='Smoor',
            gs1_category='Food & Beverages',
            gs1_subcategory='Dark Chocolates',
            mrp=Decimal('195.00'),
            net_quantity=Decimal('100.00'),
            unit='g',
            is_veg=True,
            is_food=True,
            source='GS1_SAMPLE_FIXTURE',
            source_verification_status='SAMPLE_FIXTURE',
        )
        FMCGProductSection.objects.create(
            fmcg_product=self.fmcg,
            section_key='company_details',
            section_name='Company Details',
            section_order=1,
            section_data={'Brand': 'Smoor', 'Country of Origin': 'India'},
            data_source='GS1',
        )

    def test_full_six_state_workflow_and_strict_rbac(self):
        # 1. Manager creates linked SKU from FMCG Master (starts DRAFT, is_active=False)
        self.client.force_authenticate(user=self.manager)
        create_res = self.client.post(
            '/api/admin/skus/',
            {
                'fmcg_product_id': self.fmcg.id,
                'category': self.category.id,
                'department': 'Confectionery',
                'tags': ['premium', 'dark-chocolate'],
                'is_featured': True,
                'store_id': self.store.id,
                'purchase_price': '140.00',
                'selling_price': '185.00',
                'stock_unit': 'bar',
                'reorder_level': 10,
                'initial_stock': 25,
                'sku_status': 'LIVE',  # Ignored / forbidden self-publish; forced DRAFT by backend for manager or 403
            },
            format='json',
        )
        self.assertEqual(create_res.status_code, status.HTTP_403_FORBIDDEN)

        # Manager creates properly without privilege escalation
        create_ok = self.client.post(
            '/api/admin/skus/',
            {
                'fmcg_product_id': self.fmcg.id,
                'category': self.category.id,
                'department': 'Confectionery',
                'tags': ['premium', 'dark-chocolate'],
                'is_featured': True,
                'store_id': self.store.id,
                'purchase_price': '140.00',
                'selling_price': '185.00',
                'stock_unit': 'bar',
                'reorder_level': 10,
                'initial_stock': 25,
            },
            format='json',
        )
        self.assertEqual(create_ok.status_code, status.HTTP_201_CREATED)
        sku_id = create_ok.data['id']
        sku = Product.objects.get(id=sku_id)
        self.assertEqual(sku.sku_status, 'DRAFT')
        self.assertFalse(sku.is_active)
        self.assertEqual(sku.department, 'Confectionery')
        self.assertEqual(sku.tags, ['premium', 'dark-chocolate'])
        self.assertTrue(sku.is_featured)
        self.assertEqual(create_ok.data['fmcg_master']['gtin'], '8909350054898')
        self.assertEqual(len(create_ok.data['fmcg_master']['sections']), 1)
        # Zero auto-Category created for 'Food & Beverages'
        self.assertFalse(Category.objects.filter(name='Food & Beverages').exists())

        # Duplicate standalone SKU for same FMCG Master is rejected
        dup_sku = self.client.post(
            '/api/admin/skus/',
            {'fmcg_product_id': self.fmcg.id, 'category': self.category.id},
            format='json',
        )
        self.assertEqual(dup_sku.status_code, status.HTTP_400_BAD_REQUEST)

        # 2. Manager cannot set is_active=True via PATCH or hit verify/publish/reject/archive
        self.assertEqual(
            self.client.patch(f'/api/admin/skus/{sku_id}/', {'is_active': True}, format='json').status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.post(f'/api/admin/skus/{sku_id}/verify/', {'approve': True}, format='json').status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.post(f'/api/admin/skus/{sku_id}/publish/', {}, format='json').status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.post(f'/api/admin/skus/{sku_id}/reject/', {'reason': 'No'}, format='json').status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.post(f'/api/admin/skus/{sku_id}/archive/', {}, format='json').status_code,
            status.HTTP_403_FORBIDDEN,
        )

        # 3. Manager submits for verification
        sub_res = self.client.post(f'/api/admin/skus/{sku_id}/submit-verification/', {}, format='json')
        self.assertEqual(sub_res.status_code, status.HTTP_200_OK)
        self.assertEqual(sub_res.data['product']['workflow']['sku_status'], 'PENDING_VERIFICATION')

        # 4. CEO rejects without reason -> 400; rejects WITH reason -> REJECTED
        self.client.force_authenticate(user=self.ceo)
        self.assertEqual(
            self.client.post(f'/api/admin/skus/{sku_id}/reject/', {}, format='json').status_code,
            status.HTTP_400_BAD_REQUEST,
        )
        rej_res = self.client.post(
            f'/api/admin/skus/{sku_id}/reject/',
            {'reason': 'Update Hindi packaging keyword'},
            format='json',
        )
        self.assertEqual(rej_res.status_code, status.HTTP_200_OK)
        self.assertEqual(rej_res.data['product']['workflow']['sku_status'], 'REJECTED')
        self.assertEqual(rej_res.data['product']['workflow']['rejection_reason'], 'Update Hindi packaging keyword')

        # 5. Manager reopens DRAFT & re-submits; Admin verifies then publishes LIVE
        self.client.force_authenticate(user=self.manager)
        self.assertEqual(
            self.client.post(f'/api/admin/skus/{sku_id}/reopen-draft/', {}, format='json').status_code,
            status.HTTP_200_OK,
        )
        self.assertEqual(
            self.client.post(f'/api/admin/skus/{sku_id}/submit-verification/', {}, format='json').status_code,
            status.HTTP_200_OK,
        )

        # Cannot publish directly before VERIFIED
        self.client.force_authenticate(user=self.admin)
        self.assertEqual(
            self.client.post(f'/api/admin/skus/{sku_id}/publish/', {}, format='json').status_code,
            status.HTTP_400_BAD_REQUEST,
        )

        # CEO verifies & Admin publishes
        self.client.force_authenticate(user=self.ceo)
        ver_res = self.client.post(f'/api/admin/skus/{sku_id}/verify/', {'approve': True}, format='json')
        self.assertEqual(ver_res.status_code, status.HTTP_200_OK)
        self.assertEqual(ver_res.data['product']['workflow']['verified_by_name'], self.ceo.phone)

        self.client.force_authenticate(user=self.admin)
        pub_res = self.client.post(f'/api/admin/skus/{sku_id}/publish/', {}, format='json')
        self.assertEqual(pub_res.status_code, status.HTTP_200_OK)
        sku.refresh_from_db()
        self.assertEqual(sku.sku_status, 'LIVE')
        self.assertTrue(sku.is_active)
        self.assertEqual(sku.verified_by_id, self.ceo.id)
        self.assertEqual(sku.published_by_id, self.admin.id)

        # Audit logs recorded full lifecycle
        logs_res = self.client.get(f'/api/admin/skus/{sku_id}/audit-logs/')
        self.assertEqual(logs_res.status_code, status.HTTP_200_OK)
        actions = [entry['action'] for entry in logs_res.data]
        self.assertIn('SUBMITTED_FOR_VERIFICATION', actions)
        self.assertIn('REJECTED', actions)
        self.assertIn('VERIFIED', actions)
        self.assertIn('PUBLISHED', actions)


class StorefrontVisibilityIsolationTests(APITestCase):
    def setUp(self):
        User = get_user_model()
        self.store = Store.objects.create(
            name='Storefront Iso',
            address='12 Retail Blvd',
            short_code='SFI',
            is_active=True,
        )
        self.customer = User.objects.create_user(
            phone='9999900031',
            email='shopper@exidash.test',
            password='pass1234',
            role='CUSTOMER',
            is_staff=False,
        )
        self.category = Category.objects.create(name='Beverages Iso')
        self.brand = Brand.objects.create(name='IsoBrand')

        self.live_sku = Product.objects.create(
            name='Iso Mango Juice 1L',
            barcode='8909990001001',
            sku='ISO-MANGO-LIVE',
            category=self.category,
            brand=self.brand,
            mrp=Decimal('90.00'),
            net_quantity=Decimal('1'),
            unit='L',
            sku_status='LIVE',
            is_active=True,
        )
        self.draft_sku = Product.objects.create(
            name='Iso Mango Draft 1L',
            barcode='8909990001002',
            sku='ISO-MANGO-DRAFT',
            category=self.category,
            brand=self.brand,
            mrp=Decimal('90.00'),
            net_quantity=Decimal('1'),
            unit='L',
            sku_status='DRAFT',
            is_active=True,  # Even with is_active=True forced at DB level, non-LIVE must stay hidden
        )
        self.rejected_sku = Product.objects.create(
            name='Iso Mango Rejected 1L',
            barcode='8909990001003',
            sku='ISO-MANGO-REJ',
            category=self.category,
            brand=self.brand,
            mrp=Decimal('90.00'),
            net_quantity=Decimal('1'),
            unit='L',
            sku_status='REJECTED',
            is_active=False,
        )

        StoreProduct.objects.create(
            store=self.store, product=self.live_sku, price=Decimal('85.00'), is_active=True, is_recommended=True
        )
        StoreProduct.objects.create(
            store=self.store, product=self.draft_sku, price=Decimal('85.00'), is_active=True, is_recommended=True
        )
        self.collection = Collection.objects.create(title='Iso Promo', slug='iso-promo', store=self.store, is_active=True)
        self.collection.products.add(self.live_sku, self.draft_sku, self.rejected_sku)

    def test_only_live_skus_are_visible_on_storefront_and_cart(self):
        self.client.force_authenticate(user=self.customer)

        # 1. Product list & search
        list_res = self.client.get('/api/catalog/products/')
        self.assertEqual(list_res.status_code, status.HTTP_200_OK)
        rows = list_res.data['results'] if isinstance(list_res.data, dict) else list_res.data
        ids = [r['id'] for r in rows]
        self.assertEqual(ids, [self.live_sku.id])

        # 2. Retrieve non-live SKU returns 404
        self.assertEqual(self.client.get(f'/api/catalog/products/{self.draft_sku.id}/').status_code, status.HTTP_404_NOT_FOUND)

        # 3. Suggestions, Recommended, By Barcode, Collections
        from django.core.cache import cache
        cache.delete('sugg:0:mango:5:0:0')
        sug_res = self.client.get('/api/catalog/products/suggestions/?q=Mango')
        self.assertEqual(sug_res.status_code, status.HTTP_200_OK)
        sug_ids = [item['id'] for item in sug_res.data.get('suggestions', [])]
        self.assertIn(self.live_sku.id, sug_ids)
        self.assertNotIn(self.draft_sku.id, sug_ids)
        self.assertNotIn(self.rejected_sku.id, sug_ids)

        rec_res = self.client.get(f'/api/catalog/products/recommended/?store_id={self.store.id}')
        self.assertEqual(rec_res.status_code, status.HTTP_200_OK)
        rec_ids = [item['id'] for item in rec_res.data]
        self.assertIn(self.live_sku.id, rec_ids)
        self.assertNotIn(self.draft_sku.id, rec_ids)

        self.assertEqual(
            self.client.get(f'/api/catalog/products/by_barcode/?barcode={self.draft_sku.barcode}').status_code,
            status.HTTP_404_NOT_FOUND,
        )
        self.assertEqual(
            self.client.get(f'/api/catalog/products/by_barcode/?barcode={self.live_sku.barcode}').status_code,
            status.HTTP_200_OK,
        )

        col_res = self.client.get(f'/api/catalog/collections/{self.collection.slug}/?store_id={self.store.id}')
        self.assertEqual(col_res.status_code, status.HTTP_200_OK)
        col_prod_ids = [p['id'] for p in col_res.data.get('products', [])]
        self.assertEqual(col_prod_ids, [self.live_sku.id])

        # 4. Cart add & sync reject non-live SKUs
        bad_cart = self.client.post('/api/orders/cart/add/', {'product_id': self.draft_sku.id, 'quantity': 1}, format='json')
        self.assertEqual(bad_cart.status_code, status.HTTP_400_BAD_REQUEST)
        good_cart = self.client.post('/api/orders/cart/add/', {'product_id': self.live_sku.id, 'quantity': 1}, format='json')
        self.assertEqual(good_cart.status_code, status.HTTP_200_OK)
        sync_res = self.client.post(
            '/api/orders/cart/sync/',
            {'items': [{'product_id': self.rejected_sku.id, 'quantity': 2}]},
            format='json',
        )
        self.assertEqual(sync_res.status_code, status.HTTP_200_OK)
        cart = Cart.objects.get(user=self.customer)
        self.assertFalse(CartItem.objects.filter(cart=cart, product=self.rejected_sku).exists())


class BulkImportStrictRulesTests(APITestCase):
    def setUp(self):
        User = get_user_model()
        self.store = Store.objects.create(name='Strict Bulk Store', address='1', short_code='SBS', is_active=True)
        self.cat_snacks = Category.objects.create(name='Namkeen & Chips')
        self.manager = User.objects.create_user(
            phone='9999900041',
            email='mgr_bulk@exidash.test',
            password='pass1234',
            role='MANAGER',
            is_staff=True,
            is_superuser=False,
            store=self.store,
        )
        self.admin = User.objects.create_user(
            phone='9999900042',
            email='adm_bulk@exidash.test',
            password='pass1234',
            role='ADMIN',
            is_staff=True,
            is_superuser=True,
            store=self.store,
        )
        self.master = GS1MasterProduct.objects.create(
            gtin='8909350099991',
            name='Hydrated FMCG Crackers 150g',
            brand_name='CrunchCo',
            gs1_category='Baked Goods & Savoury',
            mrp=Decimal('45.00'),
            net_quantity=Decimal('150.00'),
            unit='g',
            is_veg=True,
            is_food=True,
            fssai_license='10012345678901',
            hsn_code='190590',
            ingredients='Whole Wheat Flour, Vegetable Oil',
            primary_image='',
            source='GS1_DATAKART',
        )

    def test_sku_bulk_barcode_hydration_strict_category_and_rbac(self):
        # 1. Manager cannot upload LIVE / is_active=TRUE SKU or unknown category
        self.client.force_authenticate(user=self.manager)
        bad_priv_row = {col: '' for col in SKU_COLUMNS}
        bad_priv_row.update({
            'barcode': '8909350099991',
            'category_name': 'Namkeen & Chips',
            'sku_status': 'LIVE',
            'is_active': 'TRUE',
        })
        bad_cat_row = {col: '' for col in SKU_COLUMNS}
        bad_cat_row.update({
            'barcode': '8909350099992',
            'name': 'Missing Cat Item',
            'category_name': 'NonExistentGS1Category',
            'mrp': '20.00',
            'net_quantity': '100',
            'unit': 'g',
            'sku_status': 'DRAFT',
        })
        valid_hydrate_row = {col: '' for col in SKU_COLUMNS}
        valid_hydrate_row.update({
            'barcode': '8909350099991',
            'category_name': 'Namkeen & Chips',
            'department': 'Snacks',
            'selling_price': '42.00',
            'sku_status': 'DRAFT',
            'is_active': 'FALSE',
        })

        # First upload the two invalid rows (RBAC escalation & non-existent category)
        xlsx_bad = _build_xlsx_bytes(
            SKU_COLUMNS,
            [[bad_priv_row[c] for c in SKU_COLUMNS], [bad_cat_row[c] for c in SKU_COLUMNS]],
            sheet_name='Products',
        )
        res_bad = self.client.post(
            '/api/admin/catalog/bulk_import/',
            {'file': SimpleUploadedFile('bad_sku.xlsx', xlsx_bad, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')},
            format='multipart',
        )
        self.assertEqual(res_bad.status_code, status.HTTP_200_OK)
        self.assertEqual(res_bad.data['created'], 0)
        self.assertEqual(res_bad.data['skipped'], 2)
        self.assertFalse(Category.objects.filter(name='NonExistentGS1Category').exists())

        # Second upload hydrates from GS1MasterProduct using barcode + manual existing Store Category
        xlsx_ok = _build_xlsx_bytes(SKU_COLUMNS, [[valid_hydrate_row[c] for c in SKU_COLUMNS]], sheet_name='Products')
        res_ok = self.client.post(
            '/api/admin/catalog/bulk_import/',
            {'file': SimpleUploadedFile('ok_sku.xlsx', xlsx_ok, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')},
            format='multipart',
        )
        self.assertEqual(res_ok.status_code, status.HTTP_200_OK)
        self.assertEqual(res_ok.data['created'], 1)
        prod = Product.objects.get(barcode='8909350099991')
        self.assertEqual(prod.gs1_record_id, self.master.id)
        self.assertEqual(prod.name, 'Hydrated FMCG Crackers 150g')
        self.assertEqual(prod.mrp, Decimal('45.00'))
        self.assertEqual(prod.sku_status, 'DRAFT')
        self.assertFalse(prod.is_active)
        self.assertEqual(prod.category_id, self.cat_snacks.id)
        self.assertEqual(prod.department, 'Snacks')
        self.assertFalse(Category.objects.filter(name='Baked Goods & Savoury').exists())

    def test_audit_fixes_provider_status_gs1_lookup_source_filter_and_variant_status(self):
        self.client.force_authenticate(user=self.admin)

        # 1. provider-status includes mode, adapter_label, and sample_gtins
        prov_res = self.client.get('/api/admin/fmcg/provider-status/')
        self.assertEqual(prov_res.status_code, status.HTTP_200_OK)
        self.assertIn('mode', prov_res.data)
        self.assertIn('adapter_label', prov_res.data)
        self.assertIn('sample_gtins', prov_res.data)

        # 2. Public catalog gs1-lookup returns 404 when not found
        miss_res = self.client.get('/api/catalog/products/gs1-lookup/?barcode=9999999999999')
        self.assertEqual(miss_res.status_code, status.HTTP_404_NOT_FOUND)
        self.assertFalse(miss_res.data.get('found'))

        # 3. Admin gs1-lookup exposes both id and fmcg_product_id for local master
        hit_res = self.client.get('/api/admin/products/gs1-lookup/?barcode=8909350099991')
        self.assertEqual(hit_res.status_code, status.HTTP_200_OK)
        self.assertTrue(hit_res.data.get('found'))
        self.assertEqual(hit_res.data['data'].get('id'), self.master.id)
        self.assertEqual(hit_res.data['data'].get('fmcg_product_id'), self.master.id)

        # 4. fmcg-master supports comma-separated ?source= filter (e.g. SAMPLE_FIXTURE + GS1_DATAKART)
        GS1MasterProduct.objects.create(
            gtin='8909350099998',
            name='Sample Fixture Tea 250g',
            source='SAMPLE_FIXTURE',
            source_verification_status='SAMPLE_FIXTURE',
        )
        src_res = self.client.get('/api/admin/fmcg-master/?source=GS1_DATAKART,SAMPLE_FIXTURE')
        self.assertEqual(src_res.status_code, status.HTTP_200_OK)
        items = src_res.data.get('results', src_res.data)
        gtins = {item['gtin'] for item in items}
        self.assertIn('8909350099998', gtins)
        self.assertIn('8909350099991', gtins)

        # 5. add_variant on DRAFT parent does not leak is_active=True on child variant
        draft_parent = Product.objects.create(
            name='Draft Parent Biscuit',
            category=self.cat_snacks,
            mrp=Decimal('30.00'),
            sku='DRAFT-PAR-1',
            barcode='8909350099995',
            sku_status='DRAFT',
            is_active=False,
        )
        var_res = self.client.post(
            f'/api/admin/products/{draft_parent.id}/add-variant/',
            {'pack_size': '200g', 'mrp': '55.00'},
            format='json',
        )
        self.assertEqual(var_res.status_code, status.HTTP_201_CREATED)
        child = Product.objects.get(id=var_res.data['variant']['id'])
        self.assertEqual(child.sku_status, 'DRAFT')
        self.assertFalse(child.is_active)

    def test_separated_fmcg_and_sku_import_export_templates(self):
        self.client.force_authenticate(user=self.admin)

        # 1. Both templates download cleanly & stay structurally isolated
        fmcg_tpl_res = self.client.get('/api/admin/fmcg-master/bulk_import/template/')
        sku_tpl_res = self.client.get('/api/admin/catalog/bulk_import/template/')
        self.assertEqual(fmcg_tpl_res.status_code, status.HTTP_200_OK)
        self.assertEqual(sku_tpl_res.status_code, status.HTTP_200_OK)
        self.assertIn('exidash_fmcg_master_template.xlsx', fmcg_tpl_res.get('Content-Disposition', ''))
        self.assertIn('exidash_catalog_import_template.xlsx', sku_tpl_res.get('Content-Disposition', ''))

        fmcg_wb = openpyxl.load_workbook(io.BytesIO(fmcg_tpl_res.content))
        sku_wb = openpyxl.load_workbook(io.BytesIO(sku_tpl_res.content))
        self.assertEqual(fmcg_wb.sheetnames, ['FMCGMaster', 'Instructions & Field Guide'])
        self.assertEqual(sku_wb.sheetnames, ['Products', 'Instructions & Field Guide', 'Valid Store Categories'])

        # 2. Cross-uploading SKU template into FMCG importer MUST fail 400 (and vice versa)
        wrong_fmcg = self.client.post(
            '/api/admin/fmcg-master/bulk_import/',
            {
                'file': SimpleUploadedFile(
                    'sku_tpl.xlsx',
                    sku_tpl_res.content,
                    content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                )
            },
            format='multipart',
        )
        self.assertEqual(wrong_fmcg.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('Wrong template', wrong_fmcg.data['error'])

        wrong_sku = self.client.post(
            '/api/admin/catalog/bulk_import/',
            {
                'file': SimpleUploadedFile(
                    'fmcg_tpl.xlsx',
                    fmcg_tpl_res.content,
                    content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                )
            },
            format='multipart',
        )
        self.assertEqual(wrong_sku.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('Wrong template', wrong_sku.data['error'])

        # Cross-uploading CSV columns also fails cleanly
        wrong_fmcg_csv = self.client.post(
            '/api/admin/fmcg-master/bulk_import/',
            {'file': SimpleUploadedFile('sku.csv', b'barcode,sku,category_name,selling_price\n8901,SKU1,Namkeen & Chips,20\n', content_type='text/csv')},
            format='multipart',
        )
        self.assertEqual(wrong_fmcg_csv.status_code, status.HTTP_400_BAD_REQUEST)

        wrong_sku_csv = self.client.post(
            '/api/admin/catalog/bulk_import/',
            {'file': SimpleUploadedFile('fmcg.csv', b'gtin,name,gs1_category\n8901,Item,Snacks\n', content_type='text/csv')},
            format='multipart',
        )
        self.assertEqual(wrong_sku_csv.status_code, status.HTTP_400_BAD_REQUEST)

        # 3. FMCG primary_image fallback & existing GS1 raw_data preservation on partial update
        self.master.raw_data = {'provider': 'GS1_DATAKART', 'gtin': self.master.gtin, 'original_payload': True}
        self.master.save(update_fields=['raw_data'])
        part_res = self.client.post(
            '/api/admin/fmcg-master/bulk_import/',
            {'file': SimpleUploadedFile('fmcg_mrp.csv', b'gtin,mrp\n8909350099991,48.00\n', content_type='text/csv')},
            format='multipart',
        )
        self.assertEqual(part_res.status_code, status.HTTP_200_OK)
        self.master.refresh_from_db()
        self.assertEqual(self.master.mrp, Decimal('48.00'))
        self.assertEqual(self.master.raw_data.get('original_payload'), True)

        img_csv = SimpleUploadedFile(
            'fmcg_img.csv',
            b'gtin,name,image_urls\n8909350099977,Image Test Master,https://example.com/a.jpg; https://example.com/b.jpg\n',
            content_type='text/csv',
        )
        img_res = self.client.post('/api/admin/fmcg-master/bulk_import/', {'file': img_csv}, format='multipart')
        self.assertEqual(img_res.status_code, status.HTTP_200_OK)
        created_m = GS1MasterProduct.objects.get(gtin='8909350099977')
        self.assertEqual(created_m.primary_image, 'https://example.com/a.jpg')

        # 4. Filtered SKU export respects query params and includes Valid Store Categories tab
        Product.objects.create(
            name='Live Export Item',
            category=self.cat_snacks,
            mrp=Decimal('50.00'),
            sku='LIVE-EXP-1',
            barcode='8909350099961',
            sku_status='LIVE',
            is_active=True,
        )
        Product.objects.create(
            name='Draft Hidden Export Item',
            category=self.cat_snacks,
            mrp=Decimal('50.00'),
            sku='DRAFT-EXP-1',
            barcode='8909350099962',
            sku_status='DRAFT',
            is_active=False,
        )
        exp_live = self.client.get('/api/admin/catalog/bulk_import/export/?sku_status=LIVE')
        self.assertEqual(exp_live.status_code, status.HTTP_200_OK)
        exp_wb = openpyxl.load_workbook(io.BytesIO(exp_live.content))
        self.assertIn('Valid Store Categories', exp_wb.sheetnames)
        exported_barcodes = [row[0] for row in exp_wb['Products'].iter_rows(min_row=2, values_only=True) if row and row[0]]
        self.assertIn('8909350099961', exported_barcodes)
        self.assertNotIn('8909350099962', exported_barcodes)


class AuditRegressionTests(APITestCase):
    def setUp(self):
        User = get_user_model()
        self.store = Store.objects.create(
            name='Regression Store 1',
            address='123 Regression St',
            short_code='RS1',
            is_active=True,
        )
        self.other_store = Store.objects.create(
            name='Regression Store 2',
            address='456 Regression Ave',
            short_code='RS2',
            is_active=True,
        )
        self.admin_user = User.objects.create_user(
            phone='9999900099',
            email='audit_admin@exidash.test',
            password='pass1234',
            role='ADMIN',
            is_staff=True,
            is_superuser=True,
            store=self.store,
        )
        self.category = Category.objects.create(name='Audit Category')
        self.client.force_authenticate(user=self.admin_user)

    def test_admin_banner_serializer_uses_store_relation(self):
        from catalog.models import Banner
        from core.admin_serializers import AdminBannerSerializer

        b1 = Banner.objects.create(store=self.store, title='Store Banner', target_url='/')
        b2 = Banner.objects.create(store=None, title='Global Banner', target_url='/')
        self.assertEqual(AdminBannerSerializer(b1).data['store_name'], self.store.name)
        self.assertIsNone(AdminBannerSerializer(b2).data['store_name'])

    def test_store_customer_return_exchange_rolls_back_on_insufficient_stock(self):
        from orders.models import CustomerReturnExchange

        prod = Product.objects.create(
            name='Exchange Policy Snack',
            category=self.category,
            mrp=Decimal('40.00'),
            sku='EXC-REG-1',
            barcode='8909350088001',
            sku_status='LIVE',
            is_active=True,
            is_exchangeable=True,
            policy_type='RETURN_AND_REFUND',
            return_window_days=7,
        )
        order = Order.objects.create(
            order_id='ORD-EXC-TEST-1',
            store=self.store,
            status='DELIVERED',
            total_amount=Decimal('40.00'),
            payment_method='CASH',
            address_text='Counter',
        )
        item = OrderItem.objects.create(
            order=order,
            product=prod,
            product_name=prod.name,
            price=Decimal('40.00'),
            quantity=1,
            is_exchangeable=True,
        )

        from inventory.models import Inventory

        res = self.client.post(
            '/api/orders/customer_returns/process/',
            {
                'order_id': order.order_id,
                'item_id': item.id,
                'action': 'EXCHANGE',
                'condition': 'GOOD',
            },
            format='json',
        )
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(CustomerReturnExchange.objects.filter(order=order).count(), 0)
        self.assertEqual(Inventory.objects.filter(product=prod, store=self.store).count(), 0)

    def test_sweep_expired_inventory_respects_store_and_recalculates_expiry(self):
        from datetime import timedelta
        from django.utils import timezone
        from warehouse.models import Zone, Rack, Shelf, Bin
        from inventory.models import InventoryBatch, Inventory, StockMovement
        from inventory.services import sweep_expired_inventory

        prod = Product.objects.create(
            name='Sweep Milk',
            category=self.category,
            mrp=Decimal('30.00'),
            sku='SWP-MILK-1',
            barcode='8909350088002',
            sku_status='LIVE',
            is_active=True,
        )
        sp1 = StoreProduct.objects.create(store=self.store, product=prod, price=Decimal('30.00'), is_active=True)

        zone = Zone.objects.create(store=self.store, name='Zone A', code='ZA')
        rack = Rack.objects.create(zone=zone, rack_number=1)
        shelf = Shelf.objects.create(rack=rack, shelf_code='S1')
        bin1 = Bin.objects.create(shelf=shelf, bin_number=1)

        yesterday = timezone.now().date() - timedelta(days=1)
        next_month = timezone.now().date() + timedelta(days=30)

        expired_batch = InventoryBatch.objects.create(
            product=prod, batch_number='BATCH-EXP-1', expiry_date=yesterday, purchase_price=Decimal('20.00'), mrp=Decimal('30.00')
        )
        fresh_batch = InventoryBatch.objects.create(
            product=prod, batch_number='BATCH-FRSH-1', expiry_date=next_month, purchase_price=Decimal('20.00'), mrp=Decimal('30.00')
        )
        inv1_exp = Inventory.objects.create(store=self.store, product=prod, batch=expired_batch, bin=bin1, on_hand=Decimal('5.000'))
        Inventory.objects.create(store=self.store, product=prod, batch=fresh_batch, bin=bin1, on_hand=Decimal('4.000'))
        inv2_exp = Inventory.objects.create(store=self.other_store, product=prod, batch=expired_batch, on_hand=Decimal('7.000'))

        removed = sweep_expired_inventory(store_id=self.store.id, performed_by=self.admin_user, reference_prefix='TEST_SWEEP')
        self.assertEqual(removed, Decimal('5.000'))

        inv1_exp.refresh_from_db()
        inv2_exp.refresh_from_db()
        sp1.refresh_from_db()
        self.assertEqual(inv1_exp.on_hand, Decimal('0.000'))
        self.assertIsNone(inv1_exp.bin)
        self.assertEqual(inv2_exp.on_hand, Decimal('7.000'))
        self.assertEqual(sp1.expiry_date, next_month)
        self.assertTrue(
            StockMovement.objects.filter(
                inventory=inv1_exp, movement_type='DAMAGE', performed_by=self.admin_user, reference_id='TEST_SWEEP'
            ).exists()
        )

    def test_non_live_sku_inbound_read_and_pos_checkout_prevent_storeproduct_leak(self):
        from warehouse.models import Zone, Rack, Shelf, Bin
        from inventory.services import process_inbound_receiving
        from rest_framework.test import APIRequestFactory

        zone = Zone.objects.create(store=self.store, name='Zone B', code='ZB')
        rack = Rack.objects.create(zone=zone, rack_number=1)
        shelf = Shelf.objects.create(rack=rack, shelf_code='S1')
        bin_obj = Bin.objects.create(shelf=shelf, bin_number=1)

        draft_prod = Product.objects.create(
            name='Draft Inbound Cookie',
            category=self.category,
            mrp=Decimal('25.00'),
            sku='DRF-CK-1',
            barcode='8909350088003',
            sku_status='DRAFT',
            is_active=False,
        )
        res_data, err, code = process_inbound_receiving(
            self.admin_user,
            {
                'product_id': draft_prod.id,
                'store_id': self.store.id,
                'total_quantity': '10',
                'total_price': '180.00',
                'mrp': '25.00',
                'bin_location': bin_obj.barcode,
                'batch_number': 'BATCH-DRF-1',
            },
        )
        self.assertEqual(code, 200, msg=err)
        draft_sp = StoreProduct.objects.get(store=self.store, product=draft_prod)
        self.assertFalse(draft_sp.is_active)

        # Child variant serializer read must NOT create StoreProduct in DB
        parent_live = Product.objects.create(
            name='Loose Atta Bulk',
            category=self.category,
            mrp=Decimal('400.00'),
            net_quantity=Decimal('10.00'),
            unit='kg',
            is_loose_item=True,
            sku='LSE-ATT-10K',
            barcode='8909350088004',
            sku_status='LIVE',
            is_active=True,
        )
        StoreProduct.objects.create(store=self.store, product=parent_live, price=Decimal('380.00'), is_active=True)
        child_draft = Product.objects.create(
            name='Loose Atta 1kg Draft Variant',
            category=self.category,
            parent_product=parent_live,
            mrp=Decimal('42.00'),
            net_quantity=Decimal('1.00'),
            unit='kg',
            sku='LSE-ATT-1K-DRF',
            barcode='8909350088005',
            sku_status='DRAFT',
            is_active=False,
        )
        factory = APIRequestFactory()
        req = factory.get(f'/api/catalog/products/?store_id={self.store.id}')
        req.user = self.admin_user
        serialized = ProductSerializer(child_draft, context={'request': req}).data
        self.assertEqual(Decimal(str(serialized['price'])), Decimal('38.00'))
        self.assertFalse(StoreProduct.objects.filter(store=self.store, product=child_draft).exists())

        # Staff by_barcode on unmapped non-LIVE SKU reports is_active_in_store=False
        barcode_res = self.client.get(f'/api/catalog/products/by_barcode/?barcode={draft_prod.barcode}&store_id={self.store.id}')
        self.assertEqual(barcode_res.status_code, status.HTTP_200_OK)
        self.assertFalse(barcode_res.data['is_active_in_store'])

        # pos_checkout rejects non-LIVE SKU and rolls back all mutations
        pos_res = self.client.post(
            '/api/orders/pos_checkout/',
            {
                'store_id': self.store.id,
                'payment_method': 'CASH',
                'items': [{'product_id': draft_prod.id, 'quantity': 1}],
            },
            format='json',
        )
        self.assertEqual(pos_res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(Order.objects.filter(store=self.store).count(), 0)

    def test_gtin_direct_sku_auto_copy_and_no_prefix(self):
        from catalog.models import FMCGProductSection, GS1MasterProduct

        master = GS1MasterProduct.objects.create(
            gtin='8909350077101',
            name='AutoCopy Chana Masala 100g',
            brand_name='SpiceCo',
            gs1_category='Food / Spices',
            gs1_subcategory='Blended Spices',
            manufacturer='SpiceCo Foods Ltd',
            packaging_type='Carton Box',
            mrp=Decimal('85.00'),
            net_quantity=Decimal('100.00'),
            unit='g',
            is_veg=True,
            is_food=True,
            fssai_license='10012099000111',
            hsn_code='091091',
            country_of_origin='India',
            description='Authentic pantry spice blend.',
            ingredients='Coriander, Chilli, Cumin, Turmeric',
            shelf_life_value=12,
            shelf_life_unit='months',
            source='MANUAL_ENTRY',
        )
        FMCGProductSection.objects.create(
            fmcg_product=master,
            section_key='product_information',
            section_name='Product Information',
            section_order=1,
            section_data={'Storage Instructions': 'Keep in a cool and dry place.'},
        )
        FMCGProductSection.objects.create(
            fmcg_product=master,
            section_key='nutritional_information',
            section_name='Nutritional Information',
            section_order=2,
            section_data={
                'Allergens': 'May contain traces of mustard',
                'Nutritional Facts': {'Energy': '310 kcal', 'Protein': '12 g'},
            },
        )

        # Lookup by GTIN exposes full sku_prefill with NO SKU- prefix
        gtin_res = self.client.get(f'/api/admin/fmcg/gtin/{master.gtin}/')
        self.assertEqual(gtin_res.status_code, status.HTTP_200_OK)
        self.assertEqual(gtin_res.data['sku_prefill']['sku'], master.gtin)
        self.assertEqual(gtin_res.data['sku_prefill']['allergens'], 'May contain traces of mustard')
        self.assertEqual(gtin_res.data['sku_prefill']['nutrition_facts'].get('Energy'), '310 kcal')

        # Creating SKU by sending GTIN inside `sku` (no barcode/name/gs1_record) copies everything automatically
        create_res = self.client.post(
            '/api/admin/products/',
            {
                'sku': master.gtin,
                'category': self.category.id,
                'store_id': self.store.id,
                'selling_price': '78.00',
                'purchase_price': '62.00',
            },
            format='json',
        )
        self.assertEqual(create_res.status_code, status.HTTP_201_CREATED, msg=create_res.data)
        prod = Product.objects.get(id=create_res.data['id'])
        self.assertEqual(prod.gs1_record_id, master.id)
        self.assertEqual(prod.barcode, master.gtin)
        self.assertEqual(prod.sku, master.gtin)
        self.assertFalse(prod.sku.startswith('SKU-'))
        self.assertEqual(prod.name, master.name)
        self.assertEqual(prod.mrp, Decimal('85.00'))
        self.assertEqual(prod.allergens, 'May contain traces of mustard')
        self.assertEqual(prod.nutrition_facts.get('Energy'), '310 kcal')
        self.assertEqual(prod.variant_label, '100 g')
        self.assertEqual(prod.highlights.get('storage_instruction'), 'Keep in a cool and dry place.')
        self.assertEqual(prod.sku_status, 'DRAFT')
        self.assertFalse(prod.is_active)

        sp = StoreProduct.objects.get(store=self.store, product=prod)
        self.assertEqual(sp.price, Decimal('78.00'))
        self.assertEqual(sp.purchase_price, Decimal('62.00'))

    def test_independent_copy_skips_fmcg_linking_while_preserving_fields(self):
        from catalog.models import GS1MasterProduct

        master = GS1MasterProduct.objects.create(
            gtin='8909887766552',
            name='Unlinked Copy Mustard Oil 1L',
            brand_name='Fortune',
            mrp=Decimal('175.00'),
            net_quantity=Decimal('1.00'),
            unit='L',
            is_food=True,
            is_veg=True,
        )
        res = self.client.post(
            '/api/admin/products/',
            {
                'barcode': master.gtin,
                'sku': master.gtin,
                'name': 'Store Custom Mustard Oil 1L',
                'category': self.category.id,
                'store_id': self.store.id,
                'mrp': '175.00',
                'selling_price': '165.00',
                'search_keywords': 'fortune, kachi ghani, mustard oil, tel',
                'independent_copy': True,
            },
            format='json',
        )
        self.assertEqual(res.status_code, status.HTTP_201_CREATED, msg=res.data)
        prod = Product.objects.get(id=res.data['id'])
        self.assertIsNone(prod.gs1_record_id)
        self.assertEqual(prod.barcode, master.gtin)
        self.assertEqual(prod.name, 'Store Custom Mustard Oil 1L')
        self.assertEqual(prod.search_keywords, 'fortune, kachi ghani, mustard oil, tel')

    def test_sku_bulk_import_gtin_only_and_blank_template_preserves_copied_details(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from catalog.models import FMCGProductSection, GS1MasterProduct

        m1 = GS1MasterProduct.objects.create(
            gtin='8909350077202',
            name='GTIN CSV Oats 500g',
            brand_name='HealthGrain',
            manufacturer='Grain Mills',
            mrp=Decimal('120.00'),
            net_quantity=Decimal('500.00'),
            unit='g',
            is_veg=True,
            is_food=True,
            fssai_license='10012099000222',
            ingredients='100% Rolled Oats',
            shelf_life_value=9,
            shelf_life_unit='months',
        )
        FMCGProductSection.objects.create(
            fmcg_product=m1,
            section_key='nutritional_information',
            section_name='Nutritional Information',
            section_data={'Allergens': 'Contains Oats', 'Nutritional Facts': {'Energy': '380 kcal'}},
        )
        m2 = GS1MasterProduct.objects.create(
            gtin='8909350077203',
            name='Template GTIN Honey 250g',
            brand_name='PureHive',
            manufacturer='Hive Apiaries',
            mrp=Decimal('195.00'),
            net_quantity=Decimal('250.00'),
            unit='g',
            is_veg=True,
            is_food=True,
            fssai_license='10012099000333',
            ingredients='Wild Forest Honey',
        )

        # 1. Minimal CSV with `gtin` alias (no `barcode` column!)
        csv_minimal = (
            f"gtin,category_name,selling_price,purchase_price\n"
            f"{m1.gtin},{self.category.name},110.00,90.00\n"
        ).encode('utf-8')
        res1 = self.client.post(
            '/api/admin/catalog/bulk_import/',
            {'file': SimpleUploadedFile('gtin_minimal.csv', csv_minimal, content_type='text/csv')},
            format='multipart',
        )
        self.assertEqual(res1.status_code, status.HTTP_200_OK, msg=res1.data)
        self.assertEqual(res1.data['created'], 1)
        p1 = Product.objects.get(barcode=m1.gtin)
        self.assertEqual(p1.sku, m1.gtin)
        self.assertEqual(p1.gs1_record_id, m1.id)
        self.assertEqual(p1.name, m1.name)
        self.assertEqual(p1.allergens, 'Contains Oats')
        self.assertEqual(p1.nutrition_facts.get('Energy'), '380 kcal')
        self.assertEqual(p1.variant_label, '500 g')
        self.assertEqual(p1.highlights.get('ingredients'), '100% Rolled Oats')
        self.assertEqual(p1.sku_status, 'DRAFT')
        self.assertFalse(p1.is_active)

        # 2. Full SKU_COLUMNS row where highlight_* and barcode are blank, GTIN passed in `sku`
        row2 = {c: '' for c in SKU_COLUMNS}
        row2.update({
            'sku': m2.gtin,
            'category_name': self.category.name,
            'selling_price': '180.00',
        })
        xlsx_full = _build_xlsx_bytes(SKU_COLUMNS, [[row2[c] for c in SKU_COLUMNS]], sheet_name='Products')
        res2 = self.client.post(
            '/api/admin/catalog/bulk_import/',
            {'file': SimpleUploadedFile('sku_gtin_tpl.xlsx', xlsx_full, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')},
            format='multipart',
        )
        self.assertEqual(res2.status_code, status.HTTP_200_OK, msg=res2.data)
        self.assertEqual(res2.data['created'], 1)
        p2 = Product.objects.get(barcode=m2.gtin)
        self.assertEqual(p2.sku, m2.gtin)
        self.assertEqual(p2.gs1_record_id, m2.id)
        self.assertEqual(p2.highlights.get('ingredients'), 'Wild Forest Honey')
        self.assertEqual(p2.highlights.get('manufacturer'), 'Hive Apiaries')
        self.assertEqual(p2.highlights.get('fssai_license'), '10012099000333')

    def test_find_product_by_barcode_fallback_via_linked_gtin(self):
        from catalog.barcode_services import find_product_by_barcode
        from catalog.models import GS1MasterProduct

        master = GS1MasterProduct.objects.create(gtin='8909350077304', name='Custom Code Item', mrp=Decimal('50.00'))
        custom_sku = Product.objects.create(
            gs1_record=master,
            category=self.category,
            name='Custom Code Store Item',
            barcode='STORE-CUSTOM-77304',
            sku='SKU-CUSTOM-77304',
            mrp=Decimal('50.00'),
        )
        resolved = find_product_by_barcode(master.gtin)
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved.id, custom_sku.id)


class ImportBarcodeDataCommandTests(APITestCase):
    def test_import_barcode_data_enriches_existing_and_creates_draft(self):
        import io
        import json
        import os
        import tempfile
        from PIL import Image
        from django.core.management import call_command
        from django.test import override_settings
        from catalog.management.commands.import_barcode_data import (
            normalize_barcode_candidates,
            parse_net_content,
        )
        from catalog.models import Category, GS1MasterProduct, Product

        canonical, candidates = normalize_barcode_candidates('00690225103626')
        self.assertEqual(canonical, '690225103626')
        self.assertIn('0690225103626', candidates)
        self.assertIn('690225103626', candidates)

        self.assertEqual(parse_net_content('57 g'), (Decimal('57'), 'g'))
        self.assertEqual(parse_net_content('6 each'), (Decimal('6'), 'pcs'))
        self.assertEqual(parse_net_content(' each'), (None, ''))

        cat = Category.objects.create(name='Packaged Food')
        existing = Product.objects.create(
            category=cat,
            name='Curated Rice Title',
            barcode='0690225103626',
            sku='0690225103626',
            mrp=Decimal('120.00'),
            description='',
            sku_status='LIVE',
            is_active=True,
        )

        img_buf = io.BytesIO()
        Image.new('RGB', (40, 40), color=(20, 140, 80)).save(img_buf, format='PNG')

        with tempfile.TemporaryDirectory() as tmp_dir, override_settings(MEDIA_ROOT=tmp_dir):
            img_dir = os.path.join(tmp_dir, 'images')
            os.makedirs(img_dir, exist_ok=True)
            for fname in ('00690225103626.png', '08903622006677.png'):
                with open(os.path.join(img_dir, fname), 'wb') as f:
                    f.write(img_buf.getvalue())

            payload = [
                {
                    'gtin': '00690225103626',
                    'product_name': 'GS1 Short Name',
                    'product_description': 'GS1 Official Description',
                    'brand_name': 'INDIA GATE',
                    'category': 'Food',
                    'country_of_origin': 'India',
                    'packaging_type': 'Pouch',
                    'net_content': '1000 g',
                    'mrp': {'amount': 99, 'currency': 'INR'},
                    'company_name': 'KRBL Limited',
                    'customer_care_phone': '1800123456',
                    'verified': True,
                    'lookup_status': 'found',
                    'source_url': 'https://example.com/1',
                    'image_file': 'images/00690225103626.png',
                },
                {
                    'gtin': '08903622006677',
                    'product_name': 'New Draft Diaper Pack',
                    'product_description': 'New draft description',
                    'brand_name': 'MAMYPOKO',
                    'category': 'Food',
                    'country_of_origin': 'India',
                    'net_content': '5 each',
                    'mrp': {'amount': 115, 'currency': 'INR'},
                    'verified': True,
                    'lookup_status': 'found',
                    'image_file': 'images/08903622006677.png',
                },
            ]
            json_path = os.path.join(tmp_dir, 'barcode_data.json')
            with open(json_path, 'w', encoding='utf-8') as f:
                json.dump(payload, f)

            call_command('import_barcode_data', json=json_path, images_dir=tmp_dir, create_drafts=True)

        existing.refresh_from_db()
        # Preserves curated title & MRP while enriching missing description, GS1 link, highlights, and image
        self.assertEqual(existing.name, 'Curated Rice Title')
        self.assertEqual(existing.mrp, Decimal('120.00'))
        self.assertEqual(existing.description, 'GS1 Official Description')
        self.assertIsNotNone(existing.gs1_record_id)
        self.assertTrue(existing.image_primary.name.endswith('.webp'))
        self.assertEqual(existing.highlights.get('manufacturer'), 'KRBL Limited')

        draft = Product.objects.get(barcode='8903622006677')
        self.assertEqual(draft.sku_status, 'DRAFT')
        self.assertFalse(draft.is_active)
        self.assertEqual(draft.unit, 'pcs')
        self.assertEqual(GS1MasterProduct.objects.count(), 2)
        sec_names = list(draft.gs1_record.sections.order_by('section_order').values_list('section_name', flat=True))
        self.assertEqual(sec_names, ['Company Details', 'Product Information'])
