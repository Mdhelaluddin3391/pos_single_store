from django.contrib import admin
from .models import CustomerReturnExchange

@admin.register(CustomerReturnExchange)
class CustomerReturnExchangeAdmin(admin.ModelAdmin):
    list_display = ('action', 'order', 'order_item', 'condition', 'quantity', 'refund_amount', 'processed_by', 'created_at')
    list_filter = ('action', 'condition', 'created_at')
    search_fields = ('order__order_id', 'order__invoice_number', 'order_item__product_name')
