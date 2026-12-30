from django.urls import path
from .views import a4_gst_invoice_view, digital_receipt_view, qr_image_view

urlpatterns = [
    path('bill/<str:invoice_id>/a4/', a4_gst_invoice_view, name='public_a4_gst_invoice'),
    path('bill/<str:invoice_id>/qr.png', qr_image_view, name='public_digital_receipt_qr_png'),
    path('bill/<str:invoice_id>/', digital_receipt_view, name='public_digital_receipt'),
    path('receipt/<str:invoice_id>/', digital_receipt_view, name='public_digital_receipt_alt'),
]
