import logging
from celery import shared_task
from django.core.cache import cache
from django.conf import settings

logger = logging.getLogger(__name__)

@shared_task(bind=True, max_retries=3, default_retry_delay=5, ignore_result=True)
def send_sms_otp_task(self, phone, otp):
    """
    Asynchronous Celery task for sending SMS OTPs without blocking the HTTP request thread.
    """
    try:
        from core.utils.notifications import send_sms_otp_sync
        return send_sms_otp_sync(phone, otp)
    except Exception as exc:
        logger.warning(f"SMS OTP task failed for {phone}: {exc}. Retrying...")
        try:
            self.retry(exc=exc)
        except Exception:
            logger.error(f"SMS OTP task permanently failed for {phone}: {exc}")
            return False

@shared_task(bind=True, max_retries=3, default_retry_delay=5, ignore_result=True)
def send_sms_message_task(self, phone, message):
    """
    Asynchronous Celery task for sending transactional SMS notifications.
    """
    try:
        from core.utils.notifications import send_sms_message_sync
        return send_sms_message_sync(phone, message)
    except Exception as exc:
        logger.warning(f"SMS message task failed for {phone}: {exc}. Retrying...")
        try:
            self.retry(exc=exc)
        except Exception:
            logger.error(f"SMS message task permanently failed for {phone}: {exc}")
            return False

@shared_task(ignore_result=True)
def send_vendor_inbound_alert_task(vendor_id, product_name, quantity, purchase_price, selling_price, batch_number, store_name):
    """
    Asynchronous Celery task: Sends an English transactional SMS to a vendor when their stock is received at a store.
    """
    try:
        from vendors.models import Vendor
        from core.utils.notifications import send_sms_message_sync
        vendor = Vendor.objects.filter(id=vendor_id, is_active=True).first()
        if not vendor or not vendor.phone:
            logger.info(f"Vendor #{vendor_id} has no phone or is inactive. Inbound SMS skipped.")
            return False

        qty_display = int(quantity) if float(quantity).is_integer() else f"{float(quantity):.2f}"
        msg = (
            f"Dear {vendor.name}, your stock for {product_name} has been received at {store_name}. "
            f"Qty: {qty_display} units | Inward Cost: Rs.{float(purchase_price):.2f} | "
            f"Selling Price: Rs.{float(selling_price):.2f} | Batch: {batch_number}. "
            f"Your stock is now active on FinovaPOS. - Team FinovaPOS"
        )
        return send_sms_message_sync(vendor.phone, msg)
    except Exception as exc:
        logger.error(f"Error sending vendor inbound alert for Vendor #{vendor_id}: {exc}")
        return False

@shared_task(ignore_result=True)
def send_daily_vendor_sales_digest_task(target_date_str=None):
    """
    Scheduled nightly Celery task (at 21:00 IST / 9:00 PM):
    Aggregates all daily sales per vendor and sends a single consolidated SMS to each vendor.
    """
    try:
        import datetime
        from decimal import Decimal
        from django.db.models import Sum, Count, F, DecimalField, ExpressionWrapper
        from django.utils import timezone
        from orders.models import OrderItem
        from core.utils.notifications import send_sms_message_sync

        if target_date_str:
            target_date = datetime.date.fromisoformat(target_date_str)
        else:
            target_date = timezone.localdate()

        line_sales_expr = ExpressionWrapper(
            F('price') * F('quantity'),
            output_field=DecimalField(max_digits=14, decimal_places=2),
        )
        vendor_rows = (
            OrderItem.objects.filter(
                vendor__vendor_type='CONSIGNMENT_PARTNER',
                vendor__is_active=True,
                order__created_at__date=target_date,
                is_cancelled=False,
            )
            .exclude(order__status='CANCELLED')
            .values('vendor_id', 'vendor__name', 'vendor__phone')
            .annotate(
                total_quantity=Sum('quantity'),
                total_sales=Sum(line_sales_expr),
                total_payout=Sum('vendor_payout'),
                prod_count=Count('product_id', distinct=True) + Count('pos_item_id', distinct=True),
            )
        )

        sent_count = 0
        date_str = target_date.strftime('%d-%b-%Y')
        for row in vendor_rows:
            v_phone = row.get('vendor__phone')
            v_name = row.get('vendor__name')
            total_qty = int(row.get('total_quantity') or 0)
            if not v_phone or total_qty <= 0:
                continue

            gross_sales = Decimal(str(row.get('total_sales') or '0.00'))
            net_payout = Decimal(str(row.get('total_payout') or '0.00'))
            prod_count = int(row.get('prod_count') or 0)

            msg = (
                f"Dear {v_name}, your daily sales summary for {date_str} at FinovaPOS: "
                f"Total Units Sold: {total_qty} across {prod_count} product(s). "
                f"Gross Sales: Rs.{gross_sales:.2f}. "
                f"Net Payout: Rs.{net_payout:.2f}. "
                f"Detailed report available in your vendor ledger. - Team FinovaPOS"
            )
            if send_sms_message_sync(v_phone, msg):
                sent_count += 1

        logger.info(f"Daily vendor sales digest for {target_date} sent to {sent_count} vendor(s).")
        return sent_count
    except Exception as exc:
        logger.error(f"Error in send_daily_vendor_sales_digest_task: {exc}")
        return 0

@shared_task(ignore_result=True)
def cleanup_expired_auth_data_task():
    """Nightly Celery Beat task (3:00 AM IST): purges expired JWT blacklist rows and Django sessions to prevent DB bloat."""
    try:
        from django.core.management import call_command
        call_command('flushexpiredtokens')
        call_command('clearsessions')
        logger.info("Nightly auth cleanup completed (expired JWT tokens & sessions flushed).")
        return True
    except Exception as exc:
        logger.error(f"Error in cleanup_expired_auth_data_task: {exc}")
        return False


@shared_task(ignore_result=True)
def daily_database_backup_task():
    """Nightly Celery Beat task (2:30 AM IST): runs compressed PostgreSQL pg_dump with rolling retention."""
    try:
        from core.backup_service import run_full_postgres_backup
        res = run_full_postgres_backup()
        logger.info(f"Nightly DB backup finished: {res.get('filename')} ({res.get('size_bytes')} bytes)")
        return res
    except Exception as exc:
        logger.error(f"Error in daily_database_backup_task: {exc}")
        return {'error': str(exc)}


@shared_task(ignore_result=True)
def expire_store_app_sessions_1am_task():
    """Nightly Celery Beat task (1:00 AM IST): disconnects all paired Store App counter sessions for fresh morning login."""
    try:
        from warehouse.models import Store
        from orders.models import PosTerminal

        cleared_stores = 0
        for store_id in Store.objects.values_list('id', flat=True):
            dev_key = f'store_paired_devices:{store_id}'
            devices = cache.get(dev_key)
            if isinstance(devices, list) and devices:
                for d in devices:
                    did = d.get('device_id')
                    if did:
                        cache.set(f'revoked_pair_device:{did}', True, timeout=12 * 3600)
                cache.delete(dev_key)
                cleared_stores += 1
            for tid in PosTerminal.objects.filter(store_id=store_id).values_list('terminal_id', flat=True):
                cache.delete(f'store_term_session:{store_id}:{tid}')
        logger.info(f"[1AM-LOGOUT] Cleared paired Store App sessions for {cleared_stores} store(s).")
        return {'cleared_stores': cleared_stores}
    except Exception as exc:
        logger.error(f"Error in expire_store_app_sessions_1am_task: {exc}")
        return {'error': str(exc)}

@shared_task(ignore_result=True)
def send_order_bill_notification_task(order_id, event_type='CONFIRMED'):
    """
    Asynchronous Celery task: Sends order invoice / digital bill notification (SMS/WhatsApp)
    to customer upon order confirmation or successful delivery.
    """
    try:
        from orders.models import Order
        order = Order.objects.filter(id=order_id).select_related('store', 'user').first()
        if not order:
            return False

        phone = order.customer_phone or (order.user.phone if order.user else '')
        if not phone:
            return False

        store_name = (
            getattr(order.store, 'pos_display_name', '')
            or getattr(order.store, 'name', '')
            or 'FinovaPOS Store'
        )
        invoice_num = order.invoice_number or order.order_id or f"ED-ORD-{order.id}"
        site_url = getattr(settings, 'SITE_URL', 'http://localhost:8000').rstrip('/')
        bill_url = f"{site_url}/bill/{invoice_num}/"
        total = float(order.total_amount or 0.0)

        has_gstin = bool(str(getattr(order.store, 'gstin', '') or '').strip())
        if event_type == 'DELIVERED':
            doc_label = "official tax receipt" if has_gstin else "official retail receipt"
            msg = f"Dear Customer, your order #{invoice_num} (Rs.{total:.2f}) from {store_name} has been DELIVERED! View your {doc_label}: {bill_url}"
        else:
            doc_label = "official tax invoice slip" if has_gstin else "official retail bill slip"
            msg = f"Dear Customer, your order #{invoice_num} (Rs.{total:.2f}) from {store_name} is CONFIRMED! View your {doc_label}: {bill_url}"

        import os
        from core.utils.notifications import clean_indian_phone, send_sms_message_sync
        from core.whatsapp_service import is_store_whatsapp_configured, send_whatsapp_message
        from orders.digital_receipt_service import format_whatsapp_bill_text

        clean_p = clean_indian_phone(phone)
        store_obj = getattr(order, 'store', None)
        if store_obj and getattr(store_obj, 'whatsapp_bill_enabled', False) and is_store_whatsapp_configured(store_obj) and clean_p and len(clean_p) == 10:
            wa_msg = format_whatsapp_bill_text(order, store_obj)
            wa_res = send_whatsapp_message(
                store=store_obj,
                phone=clean_p,
                text_message=wa_msg,
                template_name=getattr(store_obj, 'whatsapp_bill_template', '') or '',
                template_params=[store_name, invoice_num, f"{total:.2f}", bill_url],
            )
            logger.info(f"[WHATSAPP API BILL] Order #{order.id} ({event_type}) to {clean_p}: sent={wa_res['sent']} err={wa_res.get('error')}")

        live_sms = os.environ.get('SMS_LIVE_SENDING_ENABLED', 'False').lower() == 'true'
        if live_sms and clean_p and len(clean_p) == 10:
            send_sms_message_sync(clean_p, msg)
        logger.info(f"[E-BILL DISPATCH] Order #{order.id} {event_type} notification processed for {clean_p or phone}")
        return True
    except Exception as e:
        logger.error(f"Error sending order bill notification for Order #{order_id}: {e}")
        return False


@shared_task(ignore_result=True)
def send_paylater_monthly_due_reminders_task(dry_run=True, store_id=None, respect_window=False):
    """
    Scheduled / On-demand Celery task (WhatsApp API-first):
    Iterates over stores with Pay Later monthly alerts enabled.
    When respect_window=True (Celery Beat), checks each store's configured
    month day range (start_day..end_day) AND daily time window (start_time..end_time)
    and sends at most 1 WhatsApp API alert per customer per day.
    """
    try:
        from decimal import Decimal
        from django.utils import timezone
        from orders.models import PosCustomer, PayLaterReminderLog
        from warehouse.models import Store
        from core.utils.notifications import clean_indian_phone
        from core.whatsapp_service import (
            is_store_in_paylater_alert_window,
            is_store_whatsapp_configured,
            send_whatsapp_message,
        )

        local_today = timezone.localtime(timezone.now()).date()
        stores_qs = Store.objects.filter(is_active=True)
        if store_id:
            stores_qs = stores_qs.filter(id=store_id)
        else:
            stores_qs = stores_qs.filter(paylater_alert_enabled=True, whatsapp_api_enabled=True)

        processed_count = 0
        sent_count = 0
        failed_count = 0
        skipped_count = 0
        total_due_processed = Decimal('0.00')
        log_entries = []

        for store_obj in stores_qs:
            if respect_window and not is_store_in_paylater_alert_window(store_obj):
                continue

            wa_ready = is_store_whatsapp_configured(store_obj)
            if not dry_run and not wa_ready:
                logger.info(f"[PAYLATER AUTO-ALERT] Skipping Store #{store_obj.id}: WhatsApp API not configured.")
                continue

            store_name = store_obj.pos_display_name or store_obj.name or 'Store'
            store_phone = store_obj.support_phone or ''
            end_day_label = getattr(store_obj, 'paylater_alert_end_day', 30) or 30

            customers = PosCustomer.objects.filter(
                tenant_id=store_obj.tenant_id,
                total_due__gt=Decimal('0.00'),
            )
            if store_id or Store.objects.filter(tenant_id=store_obj.tenant_id, is_active=True, store_type__in=['SUPER_STORE', 'RETAIL_STORE']).count() > 1:
                customers = customers.filter(ledger__order__store_id=store_obj.id).distinct()

            ist_start = timezone.make_aware(
                datetime.datetime.combine(local_today, datetime.time.min),
                timezone.get_current_timezone(),
            )
            ist_end = ist_start + datetime.timedelta(days=1)
            already_sent_today_ids = set(
                PayLaterReminderLog.objects.filter(
                    customer__tenant_id=store_obj.tenant_id,
                    channel='WHATSAPP',
                    status='SENT',
                    created_at__gte=ist_start,
                    created_at__lt=ist_end,
                ).values_list('customer_id', flat=True)
            )

            for customer in customers.iterator(chunk_size=500):
                clean_phone = clean_indian_phone(customer.phone)
                if not clean_phone or len(clean_phone) != 10 or clean_phone == '0000000000':
                    continue
                if respect_window and customer.id in already_sent_today_ids:
                    skipped_count += 1
                    continue

                due = customer.total_due or Decimal('0.00')
                due_formatted = f"{float(due):.2f}"
                total_due_processed += due

                contact_line = f"\nContact: {store_phone}" if store_phone else ""
                message_text = (
                    f"Dear {customer.name},\n"
                    f"Greetings from {store_name}.\n"
                    f"Your total outstanding balance (Pay Later Due) is Rs. {due_formatted}.\n"
                    f"Kindly clear the pending dues before day {end_day_label} of this month to continue enjoying your credit facility without interruption.\n"
                    f"If you have already made the payment, please disregard this message.\n"
                    f"Thank you for your cooperation!\n"
                    f"— {store_name}{contact_line}\n\n"
                    f"_Note: This is an automated system reminder. Please do not reply directly to this message._"
                )

                if dry_run or not wa_ready:
                    log_entries.append(PayLaterReminderLog(
                        customer=customer,
                        amount_due=due,
                        channel='WHATSAPP',
                        status='SIMULATED',
                        message_text=message_text,
                        sent_by=None,
                    ))
                else:
                    res = send_whatsapp_message(
                        store=store_obj,
                        phone=clean_phone,
                        text_message=message_text,
                        template_name=getattr(store_obj, 'paylater_alert_template', '') or '',
                        template_params=[customer.name, store_name, due_formatted, str(end_day_label)],
                    )
                    log_entries.append(PayLaterReminderLog(
                        customer=customer,
                        amount_due=due,
                        channel='WHATSAPP',
                        status='SENT' if res['sent'] else 'FAILED',
                        message_text=message_text,
                        sent_by=None,
                    ))
                    if res['sent']:
                        sent_count += 1
                        already_sent_today_ids.add(customer.id)
                    else:
                        failed_count += 1

                if len(log_entries) >= 500:
                    PayLaterReminderLog.objects.bulk_create(log_entries, batch_size=500)
                    log_entries.clear()
                processed_count += 1

        if log_entries:
            PayLaterReminderLog.objects.bulk_create(log_entries, batch_size=500)

        logger.info(
            f"PayLater WhatsApp API reminders completed. Processed={processed_count}, Sent={sent_count}, Failed={failed_count}, Skipped={skipped_count}, dry_run={dry_run}"
        )
        return {
            'processed_count': processed_count,
            'sent_count': sent_count,
            'failed_count': failed_count,
            'skipped_count': skipped_count,
            'total_due_processed': float(total_due_processed),
            'simulated': dry_run,
        }
    except Exception as exc:
        logger.error(f"Error in send_paylater_monthly_due_reminders_task: {exc}")
        return {'error': str(exc)}


@shared_task(ignore_result=True)
def check_saas_subscription_alerts_task():
    """Periodic Celery Beat task: creates deduplicated trial/plan expiry alerts for ExiDash Company Console."""
    try:
        from saas.notifications import sync_subscription_expiry_notifications
        created = sync_subscription_expiry_notifications(send_email=True)
        logger.info(f"SaaS trial/subscription alert check completed: {created} new alert(s).")
        return created
    except Exception as exc:
        logger.error(f"Error in check_saas_subscription_alerts_task: {exc}")
        return 0


@shared_task(ignore_result=True)
def check_inactive_tenant_purge_task():
    """Daily Celery Beat task: warns unpaid tenants at Day 165 and archives+purges at Day 180 (6 months)."""
    try:
        from saas.lifecycle import run_inactive_purge_cycle
        res = run_inactive_purge_cycle(dry_run=False, send_email=True)
        logger.info(f"Inactive tenant purge cycle completed: {res}")
        return res
    except Exception as exc:
        logger.error(f"Error in check_inactive_tenant_purge_task: {exc}")
        return {'error': str(exc)}


