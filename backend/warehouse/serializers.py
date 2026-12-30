from rest_framework import serializers
from .models import Tenant, Store, Zone, Rack, Shelf, Bin, StagingBin


class TenantSerializer(serializers.ModelSerializer):
    class Meta:
        model = Tenant
        fields = ('id', 'name', 'slug', 'is_active', 'created_at', 'updated_at')
        read_only_fields = ('id', 'is_active', 'created_at', 'updated_at')

class StoreSerializer(serializers.ModelSerializer):
    parent_hub_name = serializers.CharField(source='parent_hub.name', read_only=True, default=None)

    class Meta:
        model = Store
        exclude = ('whatsapp_api_token',)

    def validate(self, attrs):
        st = attrs.get('store_type', getattr(self.instance, 'store_type', 'DARK_STORE'))
        if st == 'RETAIL_STORE':
            st = 'SUPER_STORE'
        parent_hub = attrs.get('parent_hub', getattr(self.instance, 'parent_hub', None))
        if parent_hub:
            if st == 'MEGA_STORE':
                raise serializers.ValidationError({'parent_hub': 'A Mega Hub cannot be linked under another Mega Hub.'})
            if parent_hub.store_type != 'MEGA_STORE':
                raise serializers.ValidationError({'parent_hub': 'Parent hub must be a MEGA_STORE facility.'})
            tenant = attrs.get('tenant', getattr(self.instance, 'tenant', None))
            if tenant and parent_hub.tenant_id != tenant.id:
                raise serializers.ValidationError({'parent_hub': 'Parent hub must belong to the same company.'})
        return attrs

class ZoneSerializer(serializers.ModelSerializer):
    class Meta:
        model = Zone
        fields = '__all__'

class RackSerializer(serializers.ModelSerializer):
    class Meta:
        model = Rack
        fields = '__all__'

class ShelfSerializer(serializers.ModelSerializer):
    class Meta:
        model = Shelf
        fields = '__all__'

class BinSerializer(serializers.ModelSerializer):
    barcode = serializers.ReadOnlyField()

    class Meta:
        model = Bin
        fields = '__all__'

class StagingBinSerializer(serializers.ModelSerializer):
    store_name = serializers.CharField(source='store.name', read_only=True)

    class Meta:
        model = StagingBin
        fields = '__all__'
