import logging

from django.db import models as django_models
from django.utils import timezone
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

try:
    import razorpay
except ImportError:
    razorpay = None

from catalog.models import Product
from ..models import Cart, CartItem, Coupon
from ..serializers import CartSerializer, CouponSerializer

logger = logging.getLogger(__name__)

from .helpers import _parse_pos_int


class CartViewSet(viewsets.ViewSet):
    permission_classes = [IsAuthenticated]

    def _get_cart(self, user):
        cart, created = Cart.objects.prefetch_related(
            'items__product__category',
            'items__product__brand',
            'items__product__store_products'
        ).get_or_create(user=user)
        return cart

    def list(self, request):
        cart = self._get_cart(request.user)
        serializer = CartSerializer(cart, context={'request': request})
        return Response(serializer.data)

    @action(detail=False, methods=['post'])
    def add(self, request):
        from core.utils.stores import resolve_request_store
        if not resolve_request_store(request, exclude_mega_for_customers=True):
            return Response({'error': 'Online delivery is not active for this area right now.'}, status=status.HTTP_400_BAD_REQUEST)
        cart = self._get_cart(request.user)
        product_id = request.data.get('product_id')
        
        try:
            quantity = int(request.data.get('quantity', 1))
            if quantity <= 0:
                return Response({'error': 'Quantity must be greater than zero'}, status=status.HTTP_400_BAD_REQUEST)
        except (ValueError, TypeError):
            return Response({'error': 'Invalid quantity'}, status=status.HTTP_400_BAD_REQUEST)
        
        pid = _parse_pos_int(product_id)
        if not pid:
            return Response({'error': 'Valid product_id is required'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            product = Product.objects.get(id=pid)
            if product.sku_status != 'LIVE' or not product.is_active:
                return Response({'error': 'Product is not available'}, status=status.HTTP_400_BAD_REQUEST)
            if getattr(product, 'is_loose_item', False):
                return Response(
                    {'error': f'{product.name} is a loose POS-only item and cannot be added to online cart.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        except Product.DoesNotExist:
            return Response({'error': 'Product not found'}, status=status.HTTP_404_NOT_FOUND)

        max_limit = getattr(product, 'max_order_quantity', None)
        cart_item, created = CartItem.objects.get_or_create(cart=cart, product=product)
        target_qty = (cart_item.quantity + quantity) if not created else quantity
        if max_limit and max_limit > 0 and target_qty > max_limit:
            return Response({
                'error': f'Maximum order limit for {product.name} is {max_limit} units per order.'
            }, status=status.HTTP_400_BAD_REQUEST)

        cart_item.quantity = target_qty
        cart_item.save()

        return Response(CartSerializer(cart, context={'request': request}).data)

    @action(detail=False, methods=['put'])
    def update_quantity(self, request):
        cart = self._get_cart(request.user)
        product_id = request.data.get('product_id')
        delta = request.data.get('delta', 0)

        try:
            delta_int = int(delta)
        except (ValueError, TypeError):
            return Response({'error': 'Invalid quantity delta'}, status=status.HTTP_400_BAD_REQUEST)

        pid = _parse_pos_int(product_id)
        if not pid:
            return Response({'error': 'Valid product_id is required'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            cart_item = CartItem.objects.get(cart=cart, product_id=pid)
            new_quantity = cart_item.quantity + delta_int
            if new_quantity > 0:
                max_limit = getattr(cart_item.product, 'max_order_quantity', None)
                if max_limit and max_limit > 0 and new_quantity > max_limit:
                    return Response({
                        'error': f'Maximum order limit for {cart_item.product.name} is {max_limit} units per order.'
                    }, status=status.HTTP_400_BAD_REQUEST)
                cart_item.quantity = new_quantity
                cart_item.save()
            else:
                cart_item.delete()
        except CartItem.DoesNotExist:
            pass

        return Response(CartSerializer(cart, context={'request': request}).data)

    @action(detail=False, methods=['delete'])
    def remove(self, request):
        cart = self._get_cart(request.user)
        product_id = request.data.get('product_id')

        pid = _parse_pos_int(product_id)
        if pid:
            CartItem.objects.filter(cart=cart, product_id=pid).delete()
        return Response(CartSerializer(cart, context={'request': request}).data)

    @action(detail=False, methods=['post'])
    def clear(self, request):
        cart = self._get_cart(request.user)
        CartItem.objects.filter(cart=cart).delete()
        return Response(CartSerializer(cart, context={'request': request}).data)

    @action(detail=False, methods=['post'])
    def sync(self, request):
        from core.utils.stores import resolve_request_store
        if not resolve_request_store(request, exclude_mega_for_customers=True):
            return Response(CartSerializer(self._get_cart(request.user), context={'request': request}).data)
        cart = self._get_cart(request.user)
        items = request.data.get('items', [])
        
        for item in items:
            if not isinstance(item, dict):
                continue
            product_id = item.get('id') or item.get('product_id')
            quantity = item.get('quantity', 1)
            try:
                qty = int(quantity)
            except (ValueError, TypeError):
                continue
            if qty <= 0:
                continue
            pid = _parse_pos_int(product_id)
            if not pid:
                continue
            try:
                product = Product.objects.get(id=pid)
                if product.sku_status != 'LIVE' or not product.is_active or getattr(product, 'is_loose_item', False):
                    continue
                cart_item, created = CartItem.objects.get_or_create(cart=cart, product=product)
                max_limit = getattr(product, 'max_order_quantity', None)
                if max_limit and max_limit > 0 and qty > max_limit:
                    qty = max_limit
                cart_item.quantity = qty
                cart_item.save()
            except Product.DoesNotExist:
                continue

        return Response(CartSerializer(cart, context={'request': request}).data)


class CouponViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [AllowAny]
    serializer_class = CouponSerializer

    def get_queryset(self):
        # FIX: Only expose currently active and valid coupons to the public
        # This prevents coupon code enumeration and hides expired/disabled promos
        now = timezone.now()
        from core.utils.stores import resolve_request_store
        store_obj = resolve_request_store(self.request, exclude_mega_for_customers=True)
        if not store_obj:
            return Coupon.objects.none()

        qs = Coupon.objects.filter(is_active=True).filter(
            django_models.Q(valid_from__isnull=True) | django_models.Q(valid_from__lte=now)
        ).filter(
            django_models.Q(valid_to__isnull=True) | django_models.Q(valid_to__gte=now)
        ).filter(
            django_models.Q(store_id=store_obj.id)
            | django_models.Q(store__isnull=True, tenant_id=store_obj.tenant_id)
        )
            
        return qs.order_by('-id')
