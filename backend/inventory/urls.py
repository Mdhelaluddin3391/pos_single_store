from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import (
    InventoryBatchViewSet, InventoryViewSet, StockMovementViewSet,
    CycleCountViewSet, CycleCountItemViewSet
)
from .procurement_views import (
    AutoReorderPOView, LowStockByVendorView, PurchaseOrderListCreateView, PurchaseOrderDetailView,
    PurchaseOrderSendWhatsAppView, PurchaseOrderPdfHtmlView, DockInwardReceivingView, PutAwayQueueView,
    ExecutePutAwayView, ProductBatchesListView, CancelStagedGRNItemView,
    QuarantineStagedGRNItemView, OutboundTransferView, FastBoxInwardReceiveView
)

router = DefaultRouter()
router.register(r'batches', InventoryBatchViewSet, basename='inventorybatch')
router.register(r'inventory', InventoryViewSet, basename='inventory')
router.register(r'movements', StockMovementViewSet, basename='stockmovement')
router.register(r'cycle-counts', CycleCountViewSet, basename='cyclecount')
router.register(r'cycle-count-items', CycleCountItemViewSet, basename='cyclecountitem')

urlpatterns = [
    # 2-Stage Enterprise Procurement & Inbound Dock
    path('procurement/auto-po/', AutoReorderPOView.as_view(), name='auto-reorder-po'),
    path('procurement/low-stock-vendors/', LowStockByVendorView.as_view(), name='low-stock-vendors'),
    path('procurement/po/', PurchaseOrderListCreateView.as_view(), name='po-list-create'),
    path('procurement/po/<str:pk>/', PurchaseOrderDetailView.as_view(), name='po-detail'),
    path('procurement/po/<str:pk>/send-whatsapp/', PurchaseOrderSendWhatsAppView.as_view(), name='po-send-whatsapp'),
    path('procurement/po/<str:pk>/pdf/', PurchaseOrderPdfHtmlView.as_view(), name='po-pdf'),
    path('procurement/receive-dock/', DockInwardReceivingView.as_view(), name='receive-dock'),
    path('procurement/putaway-queue/', PutAwayQueueView.as_view(), name='putaway-queue'),
    path('procurement/execute-putaway/', ExecutePutAwayView.as_view(), name='execute-putaway'),
    path('procurement/cancel-staged-grn-item/', CancelStagedGRNItemView.as_view(), name='cancel-staged-grn-item'),
    path('procurement/quarantine-staged-grn-item/', QuarantineStagedGRNItemView.as_view(), name='quarantine-staged-grn-item'),
    path('procurement/product-batches/', ProductBatchesListView.as_view(), name='product-batches'),
    # Inter-Store Tote / Box Replenishment
    path('procurement/outbound-transfer/', OutboundTransferView.as_view(), name='outbound-transfer'),
    path('procurement/receive-box/', FastBoxInwardReceiveView.as_view(), name='receive-box'),
    path('', include(router.urls)),
]
