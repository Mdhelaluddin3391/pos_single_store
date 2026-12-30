from decimal import Decimal
import uuid
from django.db import transaction
from django.db.models import Sum, Q
from django.utils import timezone
from django.contrib.auth import get_user_model
from rest_framework import viewsets, status
from rest_framework.views import APIView
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated

User = get_user_model()

from core.permissions import IsManagerOrAdmin
from ..models import Vendor, CategoryCommissionSlab, PartnerApplication, PartnerProductProposal
from ..serializers import PartnerProductProposalSerializer
from inventory.models import Inventory
from orders.models import OrderItem
from catalog.models import Brand, Category, Product, StoreProduct
from warehouse.models import Store
from catalog.gs1_service import lookup_gs1_product_data

from .partner_auth import _clean_phone_10, _phone_variants_q, resolve_partner_store


class PartnerPortalDashboardView(APIView):
    """
    Authenticated Partner Self-Service API:
    Allows verified & logged-in consignment partners to inspect live sales, commission deductions,
    in-custody inventory, and net payout settlements, strictly scoped by tenant and optional store.
    GET /api/vendors/partner-portal/dashboard/
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        is_mgr = bool(
            getattr(user, 'is_superuser', False)
            or getattr(user, 'role', '') in ('ADMIN', 'CEO', 'MANAGER')
        )
        store, err = resolve_partner_store(request, require_enabled=False, require_store=False)
        if err:
            return err

        if not is_mgr and store and getattr(user, 'tenant_id', None) and user.tenant_id != store.tenant_id:
            return Response(
                {'error': 'Your partner account does not belong to this store.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        tenant_id = store.tenant_id if store else getattr(user, 'tenant_id', None)
        phone = ''
        if is_mgr and request.query_params.get('phone'):
            phone = (request.query_params.get('phone') or '').strip()
        else:
            phone = getattr(user, 'phone', '') or ''

        if not phone:
            return Response({'error': 'Authentication required. Please log in with your registered phone number and password.'}, status=status.HTTP_401_UNAUTHORIZED)

        clean_phone = _clean_phone_10(phone)
        vendor_qs = Vendor.objects.filter(vendor_type='CONSIGNMENT_PARTNER')
        app_qs = PartnerApplication.objects.all()
        if tenant_id:
            vendor_qs = vendor_qs.filter(tenant_id=tenant_id)
            app_qs = app_qs.filter(tenant_id=tenant_id)

        vendor = None
        if not (is_mgr and request.query_params.get('phone')):
            vendor = vendor_qs.filter(user=user).first()
        if not vendor and clean_phone:
            vendor = vendor_qs.filter(_phone_variants_q(clean_phone)).first()

        if not vendor:
            pending_app = app_qs.filter(_phone_variants_q(clean_phone)).first()
            if pending_app:
                return Response({
                    'is_partner': False,
                    'has_application': True,
                    'application_number': pending_app.application_number,
                    'business_name': pending_app.business_name,
                    'status': pending_app.status,
                    'store_name': pending_app.store.pos_display_name or pending_app.store.name if pending_app.store_id else '',
                    'message': 'Your partner application has been received and is currently under review by the procurement team.'
                })
            return Response({'is_partner': False, 'has_application': False, 'message': 'No registered partner account found with this phone number.'}, status=status.HTTP_404_NOT_FOUND)

        from inventory.models import Inventory
        from orders.models import OrderItem

        custody_inventories = Inventory.objects.filter(vendor=vendor, on_hand__gt=0).select_related('product', 'bin')
        delivered_items = OrderItem.objects.filter(vendor=vendor, order__status='DELIVERED', is_cancelled=False).select_related('order', 'product')
        settlements_qs = vendor.settlements.all()

        # When opened on a specific branch (non-MEGA_STORE), scope stats to that store
        if store and store.store_type != 'MEGA_STORE':
            custody_inventories = custody_inventories.filter(store_id=store.id)
            delivered_items = delivered_items.filter(order__store_id=store.id)
            settlements_qs = settlements_qs.filter(Q(store_id=store.id) | Q(store__isnull=True))

        total_skus = custody_inventories.values('product_id').distinct().count()
        total_units = float(custody_inventories.aggregate(t=Sum('on_hand'))['t'] or 0.0)

        gross_sales = sum(Decimal(str(it.price)) * Decimal(str(it.quantity)) for it in delivered_items)
        commission_earned = delivered_items.aggregate(t=Sum('commission_amount'))['t'] or Decimal('0.00')
        net_payable = delivered_items.aggregate(t=Sum('vendor_payout'))['t'] or Decimal('0.00')

        unsettled_payable = delivered_items.filter(is_vendor_settled=False).aggregate(t=Sum('vendor_payout'))['t'] or Decimal('0.00')
        settled_paid = settlements_qs.filter(status='SETTLED').aggregate(t=Sum('paid_amount'))['t'] or Decimal('0.00')

        recent_sales = []
        for it in delivered_items.order_by('-order__created_at')[:25]:
            subtotal = Decimal(str(it.price)) * Decimal(str(it.quantity))
            order_ref = 'POS'
            if it.order:
                order_ref = it.order.invoice_number or it.order.order_id or f"ORD-{it.order.id}"
            recent_sales.append({
                'order_number': order_ref,
                'product_name': it.product_name,
                'quantity': it.quantity,
                'unit_price': float(it.price),
                'subtotal': float(subtotal),
                'commission_rate': float(it.commission_rate),
                'commission_amount': float(it.commission_amount),
                'net_payout': float(it.vendor_payout),
                'is_settled': it.is_vendor_settled,
                'sold_at': it.order.created_at.isoformat() if it.order else None
            })

        agreements = []
        for ag in vendor.category_agreements.filter(is_active=True).select_related('category'):
            agreements.append({
                'category_id': ag.category.id,
                'category_name': ag.category.name,
                'commission_percentage': float(ag.custom_commission_percentage)
            })

        settlements = []
        for s in settlements_qs.order_by('-settled_at')[:10]:
            settlements.append({
                'settlement_number': s.settlement_number,
                'paid_amount': float(s.paid_amount),
                'payment_method': s.payment_method,
                'transaction_reference': s.transaction_reference or 'Direct Transfer',
                'settled_at': s.settled_at.strftime('%d-%b-%Y')
            })

        return Response({
            'success': True,
            'is_partner': True,
            'partner_name': vendor.name,
            'vendor_id': vendor.id,
            'business_name': vendor.name,
            'owner_name': vendor.contact_person,
            'phone': vendor.phone,
            'city': vendor.city or '',
            'store_scope': store.short_code if store and store.store_type != 'MEGA_STORE' else 'ALL_BRANCHES',
            'upi_id': vendor.upi_id,
            'bank_name': vendor.bank_name,
            'default_commission_percentage': float(vendor.default_commission_percentage),
            'agreements': agreements,
            'summary': {
                'total_skus_in_custody': total_skus,
                'total_units_in_custody': total_units,
                'gross_sales': float(gross_sales),
                'platform_commission': float(commission_earned),
                'net_earned': float(net_payable),
                'settled_paid': float(settled_paid),
                'unsettled_balance': float(unsettled_payable)
            },
            'recent_sales': recent_sales,
            'settlements': settlements
        })


class PartnerBarcodeLookupView(APIView):
    """
    Authenticated Partner / Staff Self-Service API:
    Look up barcode in 100k+ FMCG Master Registry or local store catalog.
    Returns pre-fill data for rapid 1-scan SKU listing by consignment partners.
    GET /api/vendors/partner-barcode-lookup/?barcode=...
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        barcode = (request.query_params.get('barcode') or '').strip()
        if not barcode:
            return Response({'error': 'Please provide a barcode / GTIN to lookup.'}, status=status.HTTP_400_BAD_REQUEST)

        store, _err = resolve_partner_store(request, require_enabled=False, require_store=False)
        tenant_id = getattr(request.user, 'tenant_id', None) or (store.tenant_id if store else None)

        # 1. Check tenant-scoped local catalog first
        prod_qs = Product.objects.filter(Q(barcode=barcode) | Q(sku=barcode)).select_related('brand', 'category')
        if tenant_id:
            prod_qs = prod_qs.filter(tenant_id=tenant_id)
        local_prod = prod_qs.first()
        if local_prod:
            cat_commission = None
            if local_prod.category:
                slab = CategoryCommissionSlab.objects.filter(
                    category=local_prod.category,
                    category__tenant_id=local_prod.tenant_id,
                    is_active=True,
                ).first()
                if slab:
                    cat_commission = float(slab.default_commission_percentage)

            img_url = ''
            if local_prod.image_primary:
                try:
                    img_url = local_prod.image_primary.url
                except Exception:
                    img_url = ''

            return Response({
                'found': True,
                'barcode': barcode,
                'product_name': local_prod.name,
                'brand_name': local_prod.brand.name if local_prod.brand else '',
                'category_id': local_prod.category_id,
                'category_name': local_prod.category.name if local_prod.category else '',
                'category_commission': cat_commission,
                'mrp': float(local_prod.mrp) if local_prod.mrp else 0.0,
                'net_weight': f"{local_prod.net_quantity or ''} {local_prod.unit or ''}".strip(),
                'image_url': img_url,
                'description': local_prod.description or '',
                'source': 'LOCAL_CATALOG',
                'already_in_catalog': True,
            })

        # 2. Check tenant-scoped FMCG Master & GS1 service
        try:
            lookup_store = store or (Store.objects.filter(tenant_id=tenant_id, is_active=True).first() if tenant_id else None)
            lookup = lookup_gs1_product_data(barcode, store=lookup_store)
            if lookup and lookup.get('found'):
                cat_name = lookup.get('category') or lookup.get('gs1_category') or ''
                cat_qs = Category.objects.all()
                if tenant_id:
                    cat_qs = cat_qs.filter(tenant_id=tenant_id)
                category_obj = None
                if cat_name:
                    category_obj = cat_qs.filter(name__iexact=cat_name).first()
                    if not category_obj:
                        first_word = cat_name.split()[0] if cat_name.split() else ''
                        if len(first_word) >= 3:
                            category_obj = cat_qs.filter(name__icontains=first_word).first()

                cat_commission = None
                if category_obj:
                    slab = CategoryCommissionSlab.objects.filter(category=category_obj, is_active=True).first()
                    if slab:
                        cat_commission = float(slab.default_commission_percentage)

                img_url = lookup.get('primary_image') or ''
                if not img_url and lookup.get('image_urls'):
                    img_url = lookup.get('image_urls')[0]

                return Response({
                    'found': True,
                    'barcode': barcode,
                    'product_name': lookup.get('name') or lookup.get('title') or '',
                    'brand_name': lookup.get('brand') or lookup.get('brand_name') or '',
                    'category_id': category_obj.id if category_obj else None,
                    'category_name': category_obj.name if category_obj else cat_name,
                    'category_commission': cat_commission,
                    'mrp': float(lookup['mrp']) if lookup.get('mrp') is not None else 0.0,
                    'net_weight': f"{lookup.get('net_quantity', '')} {lookup.get('unit', '')}".strip() if lookup.get('net_quantity') else (lookup.get('unit') or ''),
                    'image_url': img_url,
                    'description': lookup.get('description') or '',
                    'source': 'FMCG_MASTER',
                    'already_in_catalog': False,
                })
        except Exception:
            pass

        return Response({
            'found': False,
            'barcode': barcode,
            'message': 'Product not found in FMCG Master registry. You can enter details manually.'
        })


class PartnerProductProposalViewSet(viewsets.ModelViewSet):
    """
    CRUD + Admin Approval workflow for Consignment Partner SKU proposals.
    Partners submit items with barcode (auto-filled or manual) and proposed batch size.
    Admin reviews and publishes directly to Store Catalog.
    """
    queryset = PartnerProductProposal.objects.all().select_related('vendor', 'category', 'created_product', 'reviewed_by').order_by('-created_at')
    serializer_class = PartnerProductProposalSerializer

    def get_permissions(self):
        if self.action in ['create', 'list', 'retrieve']:
            return [IsAuthenticated()]
        return [IsManagerOrAdmin()]

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user
        is_mgr = user.is_authenticated and (getattr(user, 'is_superuser', False) or getattr(user, 'role', '') in ['ADMIN', 'MANAGER', 'CEO'])

        phone = self.request.query_params.get('phone')
        vendor_id = self.request.query_params.get('vendor_id')
        status_param = self.request.query_params.get('status')
        search = self.request.query_params.get('search')

        if not is_mgr:
            if not user.is_authenticated:
                return PartnerProductProposal.objects.none()
            clean_user_phone = _clean_phone_10(getattr(user, 'phone', ''))
            own_q = Q(vendor__user=user)
            if clean_user_phone:
                own_q |= _phone_variants_q(clean_user_phone, field='vendor__phone')
            qs = qs.filter(own_q)
            if getattr(user, 'tenant_id', None):
                qs = qs.filter(vendor__tenant_id=user.tenant_id)
        else:
            from core.utils.tenant_scope import get_request_tenant_id
            tid = get_request_tenant_id(self.request)
            if tid:
                qs = qs.filter(vendor__tenant_id=tid)
            if phone:
                clean_phone = _clean_phone_10(phone)
                if clean_phone:
                    qs = qs.filter(_phone_variants_q(clean_phone, field='vendor__phone'))
            if vendor_id:
                qs = qs.filter(vendor_id=vendor_id)

        if status_param and status_param != 'ALL':
            qs = qs.filter(status=status_param)

        if search:
            search = search.strip()
            qs = qs.filter(
                Q(barcode__icontains=search) |
                Q(product_name__icontains=search) |
                Q(brand_name__icontains=search) |
                Q(vendor__name__icontains=search)
            )

        return qs

    def create(self, request, *args, **kwargs):
        data = request.data.copy()
        is_mgr = getattr(request.user, 'is_superuser', False) or getattr(request.user, 'role', '') in ['ADMIN', 'MANAGER', 'CEO']
        if not is_mgr:
            clean_user_phone = _clean_phone_10(getattr(request.user, 'phone', ''))
            vendor = Vendor.objects.filter(user=request.user, vendor_type='CONSIGNMENT_PARTNER').first()
            if not vendor and clean_user_phone:
                vendor = Vendor.objects.filter(_phone_variants_q(clean_user_phone), vendor_type='CONSIGNMENT_PARTNER').first()
            if not vendor:
                return Response({'error': 'No active Consignment Partner vendor linked to your account.'}, status=status.HTTP_403_FORBIDDEN)
            data['vendor'] = vendor.id
        else:
            if not data.get('vendor') and data.get('phone'):
                clean_phone = _clean_phone_10(data.get('phone'))
                vendor = Vendor.objects.filter(_phone_variants_q(clean_phone)).first() if clean_phone else None
                if vendor:
                    data['vendor'] = vendor.id

        if not data.get('vendor'):
            return Response({'error': 'Valid vendor ID or registered phone number is required.'}, status=status.HTTP_400_BAD_REQUEST)

        cat_id = data.get('category')
        if not cat_id and data.get('category_id'):
            data['category'] = data.get('category_id')

        serializer = self.get_serializer(data=data)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_201_CREATED, headers=headers)

    @action(detail=True, methods=['post'], permission_classes=[IsManagerOrAdmin])
    def approve(self, request, pk=None):
        proposal = self.get_object()
        if proposal.status == 'APPROVED':
            return Response({
                'message': 'Proposal is already approved.',
                'proposal_id': proposal.id,
                'product_id': proposal.created_product_id
            })

        with transaction.atomic():
            vendor_tenant = proposal.vendor.tenant
            # Allow admin to correct / override the product category upon approval
            target_category = proposal.category
            override_cat_id = request.data.get('category_id') or request.data.get('category')
            if override_cat_id:
                from catalog.models import Category
                cat_obj = Category.objects.filter(id=override_cat_id, tenant=vendor_tenant).first()
                if cat_obj:
                    target_category = cat_obj
                    proposal.category = cat_obj
            if not target_category:
                return Response(
                    {'error': 'Please assign or specify a valid Category before approving this proposal.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            product = Product.objects.filter(tenant=vendor_tenant, barcode=proposal.barcode).first()
            if not product:
                brand_obj = None
                if proposal.brand_name:
                    brand_obj, _ = Brand.objects.get_or_create(
                        tenant=vendor_tenant,
                        name=proposal.brand_name.strip(),
                    )

                sku_code = proposal.barcode if proposal.barcode else f"PROD-{uuid.uuid4().hex[:8].upper()}"

                product = Product.objects.create(
                    tenant=vendor_tenant,
                    barcode=proposal.barcode,
                    sku=sku_code,
                    name=proposal.product_name,
                    brand=brand_obj,
                    category=target_category,
                    mrp=proposal.mrp,
                    description=proposal.description or '',
                    sku_status='LIVE',
                    is_active=True,
                    published_by=request.user if request.user.is_authenticated else None,
                    published_at=timezone.now()
                )
            else:
                product.is_active = True
                product.sku_status = 'LIVE'
                if target_category:
                    product.category = target_category
                product.save()

            # Prefer the partner's application store (same tenant), then active non-mega store in same tenant
            origin_app = proposal.vendor.application.select_related('store').filter(
                store__isnull=False, store__tenant=vendor_tenant, store__is_active=True
            ).first()
            store = origin_app.store if origin_app else None
            if store and store.store_type == 'MEGA_STORE':
                store = None
            if not store:
                store = (
                    Store.objects.filter(tenant=vendor_tenant, is_active=True)
                    .exclude(store_type='MEGA_STORE')
                    .first()
                    or Store.objects.filter(tenant=vendor_tenant, is_active=True).first()
                )
            if store:
                StoreProduct.objects.get_or_create(
                    store=store,
                    product=product,
                    defaults={
                        'price': proposal.mrp,
                        'purchase_price': Decimal('0.00'),
                        'stock_unit': 'PIECE',
                        'is_active': True
                    }
                )

            proposal.status = 'APPROVED'
            proposal.created_product = product
            proposal.reviewed_by = request.user if request.user.is_authenticated else None
            proposal.reviewed_at = timezone.now()
            proposal.admin_notes = request.data.get('notes', proposal.admin_notes or 'Approved and published to store catalog.')
            proposal.save()

        return Response({
            'message': f"Proposal approved! SKU '{product.name}' is now active in store catalog.",
            'proposal_id': proposal.id,
            'status': proposal.status,
            'product_id': product.id,
            'product_name': product.name,
            'barcode': product.barcode,
            'sku': product.sku
        })

    @action(detail=True, methods=['post'], permission_classes=[IsManagerOrAdmin])
    def reject(self, request, pk=None):
        proposal = self.get_object()
        notes = (request.data.get('notes') or '').strip()
        if not notes:
            return Response({'error': 'Please provide rejection reasons or feedback for the partner.'}, status=status.HTTP_400_BAD_REQUEST)

        proposal.status = 'REJECTED'
        proposal.admin_notes = notes
        proposal.reviewed_by = request.user if request.user.is_authenticated else None
        proposal.reviewed_at = timezone.now()
        proposal.save()

        return Response({
            'message': 'Proposal marked as rejected.',
            'proposal_id': proposal.id,
            'status': proposal.status,
            'admin_notes': proposal.admin_notes
        })
