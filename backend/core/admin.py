from django.contrib import admin
from .models import (
    InboundTransportExpense,
    ExpenseCategory,
    StoreExpense,
    RecurringExpenseProfile,
    MonthlyAccountReconciliation
)


@admin.register(InboundTransportExpense)
class InboundTransportExpenseAdmin(admin.ModelAdmin):
    list_display = ('id', 'trip_date', 'store', 'amount', 'vehicle_type', 'vehicle_number', 'driver_name', 'payment_mode', 'created_by')
    list_filter = ('store', 'payment_mode', 'trip_date')
    search_fields = ('vehicle_type', 'vehicle_number', 'driver_name', 'driver_phone', 'notes', 'receipt_number')
    date_hierarchy = 'trip_date'
    ordering = ('-trip_date', '-created_at')


@admin.register(ExpenseCategory)
class ExpenseCategoryAdmin(admin.ModelAdmin):
    list_display = ('id', 'code', 'name', 'icon_name', 'color_code', 'is_system_default', 'is_active')
    list_filter = ('is_system_default', 'is_active')
    search_fields = ('code', 'name', 'description')


@admin.register(StoreExpense)
class StoreExpenseAdmin(admin.ModelAdmin):
    list_display = ('id', 'billing_period', 'title', 'store', 'category', 'amount', 'payment_status', 'payment_mode', 'expense_date')
    list_filter = ('billing_period', 'payment_status', 'payment_mode', 'category', 'store')
    search_fields = ('title', 'payee_name', 'vehicle_number', 'bill_number', 'notes')
    date_hierarchy = 'expense_date'


@admin.register(RecurringExpenseProfile)
class RecurringExpenseProfileAdmin(admin.ModelAdmin):
    list_display = ('id', 'title', 'store', 'category', 'default_amount', 'due_day_of_month', 'is_active')
    list_filter = ('is_active', 'category', 'store')
    search_fields = ('title', 'payee_name', 'vehicle_number')


@admin.register(MonthlyAccountReconciliation)
class MonthlyAccountReconciliationAdmin(admin.ModelAdmin):
    list_display = ('id', 'period', 'store', 'opening_total_balance', 'total_inflows', 'total_outflows', 'expected_total_closing', 'actual_total_closing', 'total_variance', 'status')
    list_filter = ('period', 'status', 'store')
    search_fields = ('period', 'audit_notes')

