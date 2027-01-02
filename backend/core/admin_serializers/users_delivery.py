from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from django.db.models import Sum, F, Q
from users.models import User, CustomerWallet
from orders.models import Order, OrderItem, Coupon, PosDiscountTier, CustomerReturnExchange
from orders.discount_utils import apply_order_discount_metrics
from catalog.models import (
    Product,
    StoreProduct,
    Category,
    Collection,
    Brand,
    Banner,
    GS1MasterProduct,
    FMCGProductSection,
    FMCGSourceRecord,
    SKUAuditLog,
)
from warehouse.models import Store, DeliveryZone
from inventory.models import Inventory, InventoryBatch, InboundLog, StockMovement
from delivery.models import RiderProfile, Delivery
from core.models import (
    InboundTransportExpense,
    ExpenseCategory,
    StoreExpense,
    RecurringExpenseProfile,
    MonthlyAccountReconciliation,
    CashBankTransfer,
    StaffPayrollEntry,
)


class AdminRiderSerializer(serializers.ModelSerializer):
    user_code = serializers.CharField(source='user.user_code', read_only=True, default=None)
    name = serializers.CharField(source='user.name', read_only=True)
    phone = serializers.CharField(source='user.phone', read_only=True)
    active_deliveries_count = serializers.SerializerMethodField()
    delivered_today_count = serializers.SerializerMethodField()
    cod_expected_today = serializers.SerializerMethodField()
    
    class Meta:
        model = RiderProfile
        fields = '__all__'

    def get_active_deliveries_count(self, obj):
        return obj.deliveries.filter(status__in=['ASSIGNED', 'OUT_FOR_DELIVERY', 'AT_STORE']).count()

    def get_delivered_today_count(self, obj):
        from django.utils import timezone
        today = timezone.localtime(timezone.now()).date()
        return obj.deliveries.filter(status='DELIVERED', delivered_at__date=today).count()

    def get_cod_expected_today(self, obj):
        from django.utils import timezone
        from decimal import Decimal
        from orders.models import OrderPayment
        from users.wallet_service import get_order_already_wallet_refunded
        today = timezone.localtime(timezone.now()).date()
        cod_dels = obj.deliveries.select_related('package__order').filter(
            status='DELIVERED',
            delivered_at__date=today,
            package__order__payment_method__iexact='COD'
        )
        total_due = Decimal('0.00')
        order_ids = []
        for d in cod_dels:
            ord_obj = d.package.order if d.package else None
            if not ord_obj:
                continue
            order_ids.append(ord_obj.id)
            wallet_used = Decimal(str(ord_obj.wallet_amount_used or 0))
            eff_wallet = max(Decimal('0.00'), wallet_used - get_order_already_wallet_refunded(ord_obj)) if wallet_used > Decimal('0.00') else Decimal('0.00')
            total_due += max(Decimal('0.00'), Decimal(str(ord_obj.total_amount or 0)) - eff_wallet)
        settled = Decimal('0.00')
        if order_ids:
            settled = OrderPayment.objects.filter(
                order_id__in=order_ids,
                payment_method='CASH'
            ).aggregate(total=Sum('amount'))['total'] or Decimal('0.00')
        return float(max(Decimal('0.00'), total_due - Decimal(str(settled))))


class AdminDeliverySerializer(serializers.ModelSerializer):
    rider_name = serializers.CharField(source='rider.user.name', read_only=True, allow_null=True)
    rider_phone = serializers.CharField(source='rider.user.phone', read_only=True, allow_null=True)
    rider_code = serializers.CharField(source='rider.user.user_code', read_only=True, allow_null=True)
    order_id = serializers.CharField(source='package.order.order_id', read_only=True)
    store_name = serializers.CharField(source='package.order.store.name', read_only=True)

    class Meta:
        model = Delivery
        fields = '__all__'


class AdminUserSerializer(serializers.ModelSerializer):
    user_code = serializers.CharField(read_only=True)
    can_hard_delete = serializers.SerializerMethodField(read_only=True)
    orders_count = serializers.SerializerMethodField(read_only=True)
    deliveries_count = serializers.SerializerMethodField(read_only=True)
    total_orders = serializers.SerializerMethodField()
    cancelled_orders = serializers.SerializerMethodField()
    total_spent = serializers.SerializerMethodField()
    store_name = serializers.CharField(source='store.name', read_only=True, default=None)
    store_type = serializers.CharField(source='store.store_type', read_only=True, default=None)
    store_code = serializers.CharField(source='store.code', read_only=True, default=None)
    registered_stores = serializers.PrimaryKeyRelatedField(
        queryset=Store.objects.all(), many=True, required=False
    )
    registered_stores_details = serializers.SerializerMethodField(read_only=True)
    addresses = serializers.SerializerMethodField()
    partner_details = serializers.SerializerMethodField(read_only=True)
    rider_details = serializers.SerializerMethodField(read_only=True)
    wallet_id = serializers.SerializerMethodField(read_only=True)
    wallet_balance = serializers.SerializerMethodField(read_only=True)
    wallet_is_frozen = serializers.SerializerMethodField(read_only=True)
    is_superuser = serializers.BooleanField(read_only=True)
    last_login = serializers.DateTimeField(read_only=True)
    password = serializers.CharField(write_only=True, required=False, allow_blank=True)
    phone = serializers.CharField(required=True)
    email = serializers.EmailField(required=False, allow_null=True, allow_blank=True)
    name = serializers.CharField(required=False, allow_blank=True)
    designation = serializers.CharField(max_length=50, required=False, allow_null=True, allow_blank=True)
    role = serializers.ChoiceField(choices=User.ROLE_CHOICES, required=False)
    store = serializers.PrimaryKeyRelatedField(queryset=Store.objects.all(), required=False, allow_null=True)
    is_active = serializers.BooleanField(required=False)

    class Meta:
        model = User
        fields = [
            'id', 'user_code', 'phone', 'email', 'password', 'name', 'role', 
            'store', 'store_name', 'store_type', 'store_code',
            'registered_stores', 'registered_stores_details',
            'designation', 'is_active', 'is_superuser', 'last_login',
            'date_joined', 'total_orders', 'cancelled_orders', 
            'total_spent', 'addresses', 'can_hard_delete', 'orders_count', 'deliveries_count',
            'partner_details', 'rider_details', 'wallet_id', 'wallet_balance', 'wallet_is_frozen',
        ]
        read_only_fields = ['is_superuser', 'last_login', 'date_joined']

    def get_registered_stores_details(self, obj):
        return [
            {
                'id': s.id,
                'name': s.name,
                'code': getattr(s, 'code', '') or '',
                'store_type': s.store_type,
            }
            for s in obj.registered_stores.all()
        ]

    def _get_wallet_obj(self, obj):
        wallet = getattr(obj, 'wallet', None)
        if wallet is None and not hasattr(obj, '_wallet_checked'):
            wallet = CustomerWallet.objects.filter(user=obj).only('id', 'balance', 'is_frozen').first()
        return wallet

    def get_wallet_id(self, obj):
        w = self._get_wallet_obj(obj)
        return w.id if w else None

    def get_wallet_balance(self, obj):
        w = self._get_wallet_obj(obj)
        return float(w.balance) if w else 0.0

    def get_wallet_is_frozen(self, obj):
        w = self._get_wallet_obj(obj)
        return bool(w.is_frozen) if w else False

    def get_addresses(self, obj):
        from users.serializers import AddressSerializer
        return AddressSerializer(obj.addresses.all(), many=True).data

    def validate_phone(self, value):
        if not value or not str(value).strip():
            raise serializers.ValidationError("Phone number is required.")
        from users.views import normalize_phone_number
        val = normalize_phone_number(str(value).strip())
        if not val or len(val) < 10:
            raise serializers.ValidationError("Enter a valid 10-digit phone number.")
        qs = User.objects.filter(phone=val)
        if self.instance:
            qs = qs.exclude(id=self.instance.id)
        if qs.exists():
            raise serializers.ValidationError("A user with this phone number already exists.")
        return val

    def validate_email(self, value):
        if not value or not str(value).strip():
            return None
        val = str(value).lower().strip()
        qs = User.objects.filter(email__iexact=val)
        if self.instance:
            qs = qs.exclude(id=self.instance.id)
        if qs.exists():
            raise serializers.ValidationError("A user with this email address already exists.")
        return val

    def validate_designation(self, value):
        if value is None:
            return None
        val = str(value).strip()
        return val if val else None

    def validate_password(self, value):
        if value and str(value).strip():
            raw = str(value).strip()
            if len(raw) < 6:
                raise serializers.ValidationError("Password must be at least 6 characters long.")
            from django.contrib.auth.password_validation import validate_password as django_validate_password
            from django.core.exceptions import ValidationError as DjangoValidationError
            try:
                django_validate_password(raw, user=self.instance)
            except DjangoValidationError as exc:
                # Keep 6-char compatibility for store staff while enforcing non-trivial passwords
                non_len_msgs = [m for m in exc.messages if 'at least 8 characters' not in m.lower()]
                if non_len_msgs:
                    raise serializers.ValidationError(non_len_msgs)
        return value

    def validate(self, attrs):
        role = attrs.get('role', getattr(self.instance, 'role', None))
        store = attrs['store'] if 'store' in attrs else getattr(self.instance, 'store', None)
        registered_stores = attrs.get('registered_stores', None)
        request = self.context.get('request')
        actor = getattr(request, 'user', None)
        from core.utils.stores import is_global_admin

        # Self-lockout & last-admin guards on updates
        if self.instance and actor:
            new_is_active = attrs.get('is_active', self.instance.is_active)
            if self.instance.id == actor.id:
                if not new_is_active:
                    raise serializers.ValidationError({
                        'is_active': 'Security restriction: You cannot suspend your own account.'
                    })
                if role and role not in ('ADMIN', 'CEO') and (self.instance.role in ('ADMIN', 'CEO') or self.instance.is_superuser):
                    raise serializers.ValidationError({
                        'role': 'Security restriction: You cannot remove your own Admin/CEO privileges.'
                    })
            was_privileged = self.instance.is_active and (self.instance.is_superuser or self.instance.role in ('ADMIN', 'CEO'))
            stays_privileged = bool(new_is_active) and (self.instance.is_superuser or role in ('ADMIN', 'CEO'))
            if was_privileged and not stays_privileged:
                from core.utils.stores import resolve_user_tenant_id
                target_tid = resolve_user_tenant_id(self.instance)
                admin_qs = User.objects.filter(
                    is_active=True
                ).filter(
                    Q(is_superuser=True) | Q(role__in=['ADMIN', 'CEO'])
                ).exclude(id=self.instance.id)
                if target_tid is not None:
                    admin_qs = admin_qs.filter(Q(tenant_id=target_tid) | Q(store__tenant_id=target_tid))
                if not admin_qs.exists():
                    raise serializers.ValidationError(
                        'Cannot suspend or demote the last active Admin/CEO account for this workspace.'
                    )

        if actor and not is_global_admin(actor):
            from core.utils.stores import resolve_user_tenant_id
            actor_tid = resolve_user_tenant_id(actor)
            if self.instance and (self.instance.is_superuser or self.instance.role == 'CEO'):
                raise serializers.ValidationError('Only a platform administrator can modify a CEO or Superuser account.')
            if role == 'CEO':
                raise serializers.ValidationError({'role': 'Only a platform administrator can assign the CEO role.'})
            if self.instance:
                inst_tid = resolve_user_tenant_id(self.instance)
                if not actor_tid or inst_tid != actor_tid:
                    raise serializers.ValidationError('You can only manage users in your tenant.')
            if store and (not actor_tid or store.tenant_id != actor_tid):
                raise serializers.ValidationError({'store': 'You can only assign users to stores in your tenant.'})
            if registered_stores is not None:
                for rs in registered_stores:
                    if not actor_tid or rs.tenant_id != actor_tid:
                        raise serializers.ValidationError({'registered_stores': 'All assigned stores must belong to your tenant.'})
            if role not in ('CUSTOMER', 'RIDER', 'PARTNER') and store is None:
                raise serializers.ValidationError({'store': 'Staff users must be assigned to a tenant store.'})
            # Enforce plan channel entitlement for channel-specific staff/rider roles
            if actor_tid and role in ('CASHIER', 'RIDER', 'PICKER_PACKER'):
                from saas.entitlements import get_tenant_subscription
                sub = get_tenant_subscription(actor_tid, auto_create=False)
                if sub:
                    if role == 'CASHIER' and not sub.plan.allow_pos:
                        raise serializers.ValidationError({'role': f'POS Cashier role is not included in your "{sub.plan.name}" plan.'})
                    if role == 'RIDER' and not sub.plan.allow_online:
                        raise serializers.ValidationError({'role': f'Delivery Rider role is not included in your "{sub.plan.name}" plan.'})
                    if role == 'PICKER_PACKER' and not (sub.plan.allow_online or sub.plan.allow_mega_hub):
                        raise serializers.ValidationError({'role': f'Picker & Packer role is not included in your "{sub.plan.name}" plan.'})
        if store is not None and role:
            stype = getattr(store, 'store_type', '')
            if role == 'CASHIER' and stype not in ('SUPER_STORE', 'RETAIL_STORE'):
                raise serializers.ValidationError({
                    'role': 'POS Cashier role can only be assigned to a Super Store (POS Counter) facility.'
                })
            if role == 'PICKER_PACKER' and stype in ('SUPER_STORE', 'RETAIL_STORE'):
                raise serializers.ValidationError({
                    'role': 'Picker & Packer role is strictly for Dark Stores (Online) or Mega Hubs, not Walk-in Super Stores.'
                })
            if role == 'RIDER' and stype in ('SUPER_STORE', 'RETAIL_STORE', 'MEGA_STORE'):
                raise serializers.ValidationError({
                    'role': 'Delivery Rider role can only be assigned to an Online Dark Store.'
                })
        # Enforce SaaS subscription max_staff limit on new staff, reactivations, or promotions to staff
        from core.utils.stores import resolve_user_tenant_id
        from saas.entitlements import check_can_create_staff, INTERNAL_STAFF_ROLES
        is_activating_or_promoting = (
            not self.instance
            or (not self.instance.is_active and attrs.get('is_active', False))
            or (self.instance.role not in INTERNAL_STAFF_ROLES and role in INTERNAL_STAFF_ROLES)
        )
        if is_activating_or_promoting and role:
            target_tid = getattr(store, 'tenant_id', None) if store else resolve_user_tenant_id(actor)
            if target_tid:
                ok_staff, staff_err = check_can_create_staff(
                    target_tid, role, exclude_user_id=getattr(self.instance, 'id', None)
                )
                if not ok_staff:
                    raise serializers.ValidationError({'role': staff_err})
        return attrs

    def create(self, validated_data):
        password = validated_data.pop('password', None)
        registered_stores = validated_data.pop('registered_stores', None)
        email = validated_data.get('email')
        if email and str(email).strip():
            validated_data['email'] = str(email).lower().strip()
        else:
            validated_data['email'] = None

        if 'phone' in validated_data:
            validated_data['phone'] = str(validated_data['phone']).strip()

        if 'designation' in validated_data:
            desig = validated_data.get('designation')
            validated_data['designation'] = str(desig).strip() if desig else None

        # Stamp tenant cleanly from assigned store or requesting actor
        if not validated_data.get('tenant'):
            target_store = validated_data.get('store')
            if target_store and getattr(target_store, 'tenant_id', None):
                validated_data['tenant_id'] = target_store.tenant_id
            else:
                request = self.context.get('request')
                actor = getattr(request, 'user', None)
                from core.utils.stores import resolve_user_tenant_id
                actor_tid = resolve_user_tenant_id(actor)
                if actor_tid:
                    validated_data['tenant_id'] = actor_tid
            
        user = User.objects.create(**validated_data)
        if password and str(password).strip():
            user.set_password(str(password).strip())
        else:
            user.set_unusable_password()

        if user.role in [
            'ADMIN', 'CEO', 'MANAGER', 'STORE_SUPERVISOR', 'INVENTORY_MANAGER',
            'PICKER_PACKER', 'ACCOUNTANT', 'CATALOG_MANAGER', 'EMPLOYEE', 'CASHIER',
        ]:
            user.is_staff = True
        user.save()

        # If created as a Rider, automatically create RiderProfile
        if user.role == 'RIDER' or user.designation == 'Delivery Rider':
            RiderProfile.objects.get_or_create(user=user)

        if registered_stores is not None:
            user.registered_stores.set(registered_stores)
        if user.store:
            user.registered_stores.add(user.store)

        return user

    def update(self, instance, validated_data):
        password = validated_data.pop('password', None)
        registered_stores = validated_data.pop('registered_stores', None)
        if password and str(password).strip():
            instance.set_password(str(password).strip())
            
        if 'email' in validated_data:
            email = validated_data.get('email')
            if email and str(email).strip():
                instance.email = str(email).lower().strip()
            else:
                instance.email = None
            validated_data.pop('email', None)

        if 'phone' in validated_data:
            instance.phone = str(validated_data.get('phone')).strip()
            validated_data.pop('phone', None)

        if 'designation' in validated_data:
            desig = validated_data.get('designation')
            instance.designation = str(desig).strip() if desig else None
            validated_data.pop('designation', None)
                
        for attr, value in validated_data.items():
            setattr(instance, attr, value)

        if instance.role in [
            'ADMIN', 'CEO', 'MANAGER', 'STORE_SUPERVISOR', 'INVENTORY_MANAGER',
            'PICKER_PACKER', 'ACCOUNTANT', 'CATALOG_MANAGER', 'EMPLOYEE', 'CASHIER',
        ]:
            instance.is_staff = True
        elif instance.role in ['CUSTOMER', 'RIDER', 'PARTNER']:
            instance.is_staff = False

        instance.save()

        if instance.role == 'RIDER' or instance.designation == 'Delivery Rider':
            RiderProfile.objects.get_or_create(user=instance)

        if registered_stores is not None:
            instance.registered_stores.set(registered_stores)
        if instance.store:
            instance.registered_stores.add(instance.store)

        return instance

    def get_total_orders(self, obj):
        if hasattr(obj, '_total_orders'):
            return obj._total_orders or 0
        return obj.orders.count()

    def get_cancelled_orders(self, obj):
        if hasattr(obj, '_cancelled_orders'):
            return obj._cancelled_orders or 0
        return obj.orders.filter(status='CANCELLED').count()

    def get_total_spent(self, obj):
        if hasattr(obj, '_total_spent'):
            return float(obj._total_spent or 0)
        return float(obj.orders.filter(status='DELIVERED').aggregate(total=Sum('total_amount'))['total'] or 0)

    def get_orders_count(self, obj):
        if hasattr(obj, '_orders_count'):
            return obj._orders_count or 0
        from orders.models import Order
        return Order.objects.filter(Q(user=obj) | Q(cashier=obj)).count()

    def get_deliveries_count(self, obj):
        if hasattr(obj, '_deliveries_count'):
            return obj._deliveries_count or 0
        from delivery.models import Delivery
        if hasattr(obj, 'rider_profile'):
            return Delivery.objects.filter(rider=obj.rider_profile).count()
        return 0

    def get_can_hard_delete(self, obj):
        return (self.get_orders_count(obj) == 0 and self.get_deliveries_count(obj) == 0)

    def get_partner_details(self, obj):
        view = self.context.get('view')
        is_detail = view and getattr(view, 'action', None) in ['retrieve', 'update', 'partial_update']
        
        # Skip partner queries on non-partner rows during list serialization
        if not is_detail and obj.role != 'PARTNER':
            return None

        from django.db.models import Q, Sum
        from decimal import Decimal
        from vendors.models import Vendor, PartnerApplication, PartnerProductProposal, VendorSettlement, PartnerCategoryAgreement
        from inventory.models import Inventory
        from orders.models import OrderItem

        clean_phone = ''.join(c for c in (obj.phone or '') if c.isdigit())
        if len(clean_phone) > 10:
            clean_phone = clean_phone[-10:]

        vendor_q = Q(user=obj)
        if clean_phone:
            vendor_q |= Q(phone=clean_phone) | Q(phone__endswith=clean_phone)

        vendor = Vendor.objects.filter(vendor_q).first()

        app_q = Q(user=obj)
        if clean_phone:
            app_q |= Q(phone=clean_phone) | Q(phone__endswith=clean_phone)
        application = PartnerApplication.objects.filter(app_q).first()

        if not vendor and not application and obj.role != 'PARTNER':
            return None

        business_name = vendor.name if vendor else (application.business_name if application else (obj.name or 'Consignment Partner'))
        owner_name = (vendor.contact_person or vendor.name) if vendor else (application.owner_name if application else (obj.name or 'Partner'))
        phone = vendor.phone if vendor else (application.phone if application else obj.phone)
        email = vendor.email if vendor else (application.email if application else obj.email)
        city = vendor.city if (vendor and vendor.city) else (application.city if (application and application.city) else '')
        address = vendor.address if (vendor and vendor.address) else (application.address if (application and application.address) else '')

        gstin = vendor.gstin if (vendor and vendor.gstin) else (application.gstin if (application and application.gstin) else '')
        pan_number = vendor.pan_number if (vendor and vendor.pan_number) else ''
        aadhaar_number = vendor.aadhaar_number if (vendor and vendor.aadhaar_number) else ''
        fssai_license = application.fssai_license if (application and application.fssai_license) else ''

        upi_id = vendor.upi_id if (vendor and vendor.upi_id) else (application.upi_id if (application and application.upi_id) else '')
        bank_name = vendor.bank_name if (vendor and vendor.bank_name) else (application.bank_name if (application and application.bank_name) else '')
        bank_account_number = vendor.bank_account_number if (vendor and vendor.bank_account_number) else (application.bank_account_number if (application and application.bank_account_number) else '')
        bank_ifsc = vendor.bank_ifsc if (vendor and vendor.bank_ifsc) else (application.bank_ifsc if (application and application.bank_ifsc) else '')
        bank_account_holder = vendor.bank_account_holder if (vendor and vendor.bank_account_holder) else (application.bank_account_holder if (application and application.bank_account_holder) else '')
        default_commission = float(vendor.default_commission_percentage) if vendor else 10.0

        total_skus = 0
        total_units = 0.0
        gross_sales = 0.0
        platform_commission = 0.0
        net_earned = 0.0
        settled_paid = 0.0
        unsettled_payable = 0.0

        if vendor:
            custody = Inventory.objects.filter(vendor=vendor, on_hand__gt=0)
            total_skus = custody.values('product_id').distinct().count()
            total_units = float(custody.aggregate(t=Sum('on_hand'))['t'] or 0.0)

            delivered_items = OrderItem.objects.filter(vendor=vendor, order__status='DELIVERED', is_cancelled=False)
            gross_sales = float(sum(Decimal(str(it.price)) * Decimal(str(it.quantity)) for it in delivered_items))
            platform_commission = float(delivered_items.aggregate(t=Sum('commission_amount'))['t'] or Decimal('0.00'))
            net_earned = float(delivered_items.aggregate(t=Sum('vendor_payout'))['t'] or Decimal('0.00'))
            unsettled_payable = float(delivered_items.filter(is_vendor_settled=False).aggregate(t=Sum('vendor_payout'))['t'] or Decimal('0.00'))
            settled_paid = float(vendor.settlements.filter(status='SETTLED').aggregate(t=Sum('paid_amount'))['t'] or Decimal('0.00'))

        agreements_list = []
        if vendor:
            for ag in vendor.category_agreements.filter(is_active=True).select_related('category'):
                agreements_list.append({
                    'id': ag.id,
                    'category_id': ag.category_id,
                    'category_name': ag.category.name,
                    'custom_commission_percentage': float(ag.custom_commission_percentage),
                    'notes': ag.notes or ''
                })

        proposals_list = []
        if vendor:
            for p in vendor.product_proposals.all().select_related('category')[:50]:
                proposals_list.append({
                    'id': p.id,
                    'barcode': p.barcode,
                    'product_name': p.product_name,
                    'brand_name': p.brand_name or '',
                    'category_name': p.category.name if p.category else (p.category_name_raw or 'General'),
                    'mrp': float(p.mrp),
                    'net_weight': p.net_weight or '',
                    'image_url': p.image_url or '',
                    'proposed_inward_quantity': p.proposed_inward_quantity,
                    'status': p.status,
                    'created_at': p.created_at.isoformat() if p.created_at else None,
                    'admin_notes': p.admin_notes or ''
                })

        settlements_list = []
        if vendor:
            for s in vendor.settlements.all().order_by('-settled_at')[:50]:
                settlements_list.append({
                    'id': s.id,
                    'settlement_number': s.settlement_number,
                    'total_sales_amount': float(s.total_sales_amount),
                    'commission_amount': float(s.commission_amount),
                    'net_payable': float(s.net_payable),
                    'paid_amount': float(s.paid_amount),
                    'payment_method': s.payment_method,
                    'transaction_reference': s.transaction_reference or '',
                    'status': s.status,
                    'settled_at': s.settled_at.isoformat() if s.settled_at else None,
                    'notes': s.notes or ''
                })

        app_data = None
        if application:
            app_data = {
                'application_number': application.application_number,
                'status': application.status,
                'category_names_text': application.category_names_text or '',
                'estimated_monthly_turnover': application.estimated_monthly_turnover or '',
                'product_description': application.product_description or '',
                'admin_notes': application.admin_notes or '',
                'created_at': application.created_at.isoformat() if application.created_at else None
            }

        return {
            'is_partner': True,
            'vendor_id': vendor.id if vendor else None,
            'vendor_type': vendor.vendor_type if vendor else 'CONSIGNMENT_PARTNER',
            'vendor_type_display': vendor.get_vendor_type_display() if vendor else 'Consignment Vendor (Platform Commission Settlement)',
            'business_name': business_name,
            'owner_name': owner_name,
            'phone': phone,
            'email': email,
            'city': city,
            'address': address,
            'gstin': gstin,
            'pan_number': pan_number,
            'aadhaar_number': aadhaar_number,
            'fssai_license': fssai_license,
            'upi_id': upi_id,
            'bank_name': bank_name,
            'bank_account_number': bank_account_number,
            'bank_ifsc': bank_ifsc,
            'bank_account_holder': bank_account_holder,
            'default_commission_percentage': default_commission,
            'summary': {
                'total_skus_in_custody': total_skus,
                'total_units_in_custody': total_units,
                'gross_sales': gross_sales,
                'platform_commission': platform_commission,
                'net_earned': net_earned,
                'settled_paid': settled_paid,
                'unsettled_payable': unsettled_payable,
            },
            'agreements': agreements_list,
            'proposals': proposals_list,
            'settlements': settlements_list,
            'application': app_data
        }

    def get_rider_details(self, obj):
        if obj.role != 'RIDER' and not hasattr(obj, 'rider_profile'):
            return None
        from delivery.models import Delivery
        rp = getattr(obj, 'rider_profile', None)
        active_delivery = None
        if rp:
            active_del = Delivery.objects.filter(
                rider=rp,
                status__in=['ASSIGNED', 'AT_STORE', 'OUT_FOR_DELIVERY']
            ).select_related('package', 'package__order').first()
            if active_del:
                active_delivery = {
                    'id': active_del.id,
                    'status': active_del.status,
                    'package_barcode': active_del.package.barcode if active_del.package else None,
                    'order_id': active_del.package.order.order_id if (active_del.package and active_del.package.order) else None,
                    'customer_name': active_del.package.order.customer_name if (active_del.package and active_del.package.order) else None,
                }
        total_delivered = Delivery.objects.filter(rider=rp, status='DELIVERED').count() if rp else 0
        return {
            'is_rider': True,
            'is_online': rp.is_online if rp else False,
            'current_latitude': float(rp.current_latitude) if (rp and rp.current_latitude) else None,
            'current_longitude': float(rp.current_longitude) if (rp and rp.current_longitude) else None,
            'last_updated': rp.last_updated.isoformat() if (rp and rp.last_updated) else None,
            'total_delivered': total_delivered,
            'active_delivery': active_delivery
        }
