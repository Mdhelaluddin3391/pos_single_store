from rest_framework import serializers
from .models import User, Address, CustomerWallet, WalletTransaction

class UserSerializer(serializers.ModelSerializer):
    registered_stores_details = serializers.SerializerMethodField()
    system_has_mega_store = serializers.SerializerMethodField()
    system_has_super_store = serializers.SerializerMethodField()
    system_has_dark_store = serializers.SerializerMethodField()
    wallet_balance = serializers.SerializerMethodField()
    requires_terms_acceptance = serializers.SerializerMethodField()
    tenant_name = serializers.SerializerMethodField()
    tenant_slug = serializers.SerializerMethodField()
    subscription = serializers.SerializerMethodField()
    can_create_taxonomy = serializers.SerializerMethodField()
    can_manage_taxonomy = serializers.SerializerMethodField()
    can_delete_taxonomy = serializers.SerializerMethodField()
    can_edit_selling_price = serializers.SerializerMethodField()
    can_view_cost = serializers.SerializerMethodField()
    capabilities = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = (
            'id', 'phone', 'name', 'email', 'role', 'designation', 'is_superuser', 'store',
            'registered_stores', 'registered_stores_details',
            'system_has_mega_store', 'system_has_super_store', 'system_has_dark_store',
            'default_delivery_time', 'wallet_balance',
            'terms_accepted_version', 'terms_accepted_at',
            'requires_terms_acceptance', 'tenant_name', 'tenant_slug', 'subscription',
            'can_create_taxonomy', 'can_manage_taxonomy', 'can_delete_taxonomy',
            'can_edit_selling_price', 'can_view_cost', 'capabilities',
        )

    def get_capabilities(self, obj):
        from core.permissions import resolve_user_capabilities
        return resolve_user_capabilities(obj, store=getattr(obj, 'store', None))

    def get_can_edit_selling_price(self, obj):
        from core.permissions import can_user_edit_selling_price
        return can_user_edit_selling_price(obj, store=getattr(obj, 'store', None))

    def get_can_view_cost(self, obj):
        from core.permissions import can_user_view_cost
        return can_user_view_cost(obj)

    def _get_tax_perms(self, obj):
        if not hasattr(self, '_tax_perms_cache'):
            self._tax_perms_cache = {}
        if obj.id not in self._tax_perms_cache:
            from core.permissions import get_taxonomy_permissions_for_user
            self._tax_perms_cache[obj.id] = get_taxonomy_permissions_for_user(obj)
        return self._tax_perms_cache[obj.id]

    def get_can_create_taxonomy(self, obj):
        return self._get_tax_perms(obj)['can_create_taxonomy']

    def get_can_manage_taxonomy(self, obj):
        return self._get_tax_perms(obj)['can_manage_taxonomy']

    def get_can_delete_taxonomy(self, obj):
        return self._get_tax_perms(obj)['can_delete_taxonomy']

    def get_requires_terms_acceptance(self, obj):
        if not obj.is_internal_staff:
            return False
        from django.conf import settings
        current_ver = getattr(settings, 'EXIDASH_TERMS_VERSION', '2026.1')
        return (obj.terms_accepted_version or '') != current_ver

    def get_tenant_name(self, obj):
        from warehouse.models import Tenant
        from core.utils.stores import resolve_user_tenant_id, is_global_admin
        tid = resolve_user_tenant_id(obj)
        tenant = Tenant.objects.filter(id=tid).only('name').first() if tid else None
        if not tenant and is_global_admin(obj):
            tenant = Tenant.objects.filter(slug='default').only('name').first()
        return tenant.name if tenant and tenant.name else 'ExiDash'

    def get_tenant_slug(self, obj):
        from warehouse.models import Tenant
        from core.utils.stores import resolve_user_tenant_id
        tid = resolve_user_tenant_id(obj)
        if not tid:
            return ''
        return Tenant.objects.filter(id=tid).values_list('slug', flat=True).first() or ''

    def get_subscription(self, obj):
        if not obj.is_internal_staff:
            return None
        try:
            from core.utils.stores import resolve_user_tenant_id
            from saas.entitlements import serialize_subscription_summary
            tid = resolve_user_tenant_id(obj)
            return serialize_subscription_summary(tid)
        except Exception:
            return None

    def get_wallet_balance(self, obj):
        wallet = getattr(obj, 'wallet', None)
        if wallet is None:
            wallet = CustomerWallet.objects.filter(user=obj).only('balance').first()
        return float(wallet.balance) if wallet else 0.0

    def get_system_has_mega_store(self, obj):
        from core.utils.stores import resolve_user_tenant_id, tenant_has_mega_store
        tid = resolve_user_tenant_id(obj)
        if tid is not None:
            return tenant_has_mega_store(tid)
        return False

    def get_system_has_super_store(self, obj):
        from core.utils.stores import resolve_user_tenant_id, tenant_has_super_store
        tid = resolve_user_tenant_id(obj)
        if tid is not None:
            return tenant_has_super_store(tid)
        return False

    def get_system_has_dark_store(self, obj):
        from core.utils.stores import resolve_user_tenant_id, tenant_has_dark_store
        tid = resolve_user_tenant_id(obj)
        if tid is not None:
            return tenant_has_dark_store(tid)
        return False
        
    def get_registered_stores_details(self, obj):
        from warehouse.serializers import StoreSerializer
        from warehouse.models import Store
        from core.utils.stores import is_global_admin, get_user_allowed_store_ids

        if is_global_admin(obj):
            return StoreSerializer(
                Store.objects.filter(is_active=True, tenant__is_active=True).order_by('id'),
                many=True,
            ).data

        allowed = get_user_allowed_store_ids(obj)
        if not allowed:
            return []
        return StoreSerializer(
            Store.objects.filter(id__in=allowed, is_active=True, tenant__is_active=True).order_by('id'),
            many=True,
        ).data

class AddressSerializer(serializers.ModelSerializer):
    is_serviceable = serializers.SerializerMethodField()
    delivery_time_minutes = serializers.SerializerMethodField()

    class Meta:
        model = Address
        fields = ['id', 'type', 'name', 'phone', 'house_no', 'street', 'landmark', 'city', 'pincode', 'delivery_instructions', 'is_default', 'latitude', 'longitude', 'is_serviceable', 'delivery_time_minutes']
        read_only_fields = ('user', 'nearest_store')

    def _get_delivery_check(self, obj):
        if hasattr(obj, '_cached_delivery_check'):
            return obj._cached_delivery_check
        if not obj.latitude or not obj.longitude:
            res = (False, None)
        else:
            try:
                from core.utils.delivery import calculate_delivery_info
                info = calculate_delivery_info(obj.latitude, obj.longitude, 0)
                store = info.get('closest_store')
                serviceable = bool(store is not None and not info.get('out_of_range', False))
                res = (serviceable, info.get('delivery_time_minutes') if serviceable else None)
            except Exception:
                res = (obj.nearest_store_id is not None, 15)
        obj._cached_delivery_check = res
        return res

    def get_is_serviceable(self, obj):
        return self._get_delivery_check(obj)[0]

    def get_delivery_time_minutes(self, obj):
        return self._get_delivery_check(obj)[1]

from .models import WishlistItem
from catalog.serializers import ProductSerializer

class WishlistItemSerializer(serializers.ModelSerializer):
    product = ProductSerializer(read_only=True)
    
    class Meta:
        model = WishlistItem
        fields = ['id', 'product', 'added_at']


class WalletTransactionSerializer(serializers.ModelSerializer):
    order_number = serializers.CharField(source='order.order_id', read_only=True, default=None)
    category_display = serializers.CharField(source='get_category_display', read_only=True)
    created_by_name = serializers.CharField(source='created_by.name', read_only=True, default=None)

    class Meta:
        model = WalletTransaction
        fields = [
            'id', 'tx_type', 'category', 'category_display', 'amount', 'balance_after',
            'order', 'order_number', 'reference_id', 'description', 'created_by_name', 'created_at',
        ]


class CustomerWalletSerializer(serializers.ModelSerializer):
    user_name = serializers.CharField(source='user.name', read_only=True)
    user_phone = serializers.CharField(source='user.phone', read_only=True)

    class Meta:
        model = CustomerWallet
        fields = [
            'id', 'user', 'user_name', 'user_phone', 'balance',
            'total_credited', 'total_debited', 'is_frozen', 'freeze_reason',
            'created_at', 'updated_at',
        ]
