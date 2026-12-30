import datetime
from django.core.management.base import BaseCommand
from django.utils import timezone
from core.tasks import send_daily_vendor_sales_digest_task


class Command(BaseCommand):
    help = "Dispatch nightly consolidated English SMS sales digest to active vendors (scheduled for 9:00 PM IST)."

    def add_arguments(self, parser):
        parser.add_argument(
            '--date',
            type=str,
            default=None,
            help="Target date in YYYY-MM-DD format (defaults to today's local date)."
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help="Simulate and print digest messages to console without dispatching SMS."
        )

    def handle(self, *args, **options):
        date_str = options.get('date')
        dry_run = options.get('dry_run', False)

        if date_str:
            try:
                target_date = datetime.date.fromisoformat(date_str)
            except ValueError:
                self.stderr.write(self.style.ERROR(f"Invalid date format: {date_str}. Use YYYY-MM-DD."))
                return
        else:
            target_date = timezone.localdate()

        self.stdout.write(self.style.NOTICE(f"Calculating vendor sales digest for {target_date} (dry_run={dry_run})..."))

        if dry_run:
            from decimal import Decimal
            from orders.models import OrderItem

            items = (
                OrderItem.objects.filter(
                    vendor__vendor_type='CONSIGNMENT_PARTNER',
                    order__created_at__date=target_date,
                )
                .exclude(order__status='CANCELLED')
                .select_related('vendor', 'order')
            )

            vendor_stats = {}
            for item in items:
                vid = item.vendor_id
                if vid not in vendor_stats:
                    vendor_stats[vid] = {
                        'vendor': item.vendor,
                        'total_quantity': 0,
                        'total_sales': Decimal('0.00'),
                        'total_payout': Decimal('0.00'),
                        'products': set(),
                    }
                qty = int(item.quantity or 0)
                price = Decimal(str(item.price or '0.00'))
                payout = Decimal(str(item.vendor_payout or '0.00'))
                vendor_stats[vid]['total_quantity'] += qty
                vendor_stats[vid]['total_sales'] += (price * qty)
                vendor_stats[vid]['total_payout'] += payout
                vendor_stats[vid]['products'].add(item.product_id)

            if not vendor_stats:
                self.stdout.write(self.style.WARNING(f"No vendor sales found for {target_date}."))
                return

            date_str_formatted = target_date.strftime('%d-%b-%Y')
            for vid, data in vendor_stats.items():
                vendor = data['vendor']
                total_qty = data['total_quantity']
                gross_sales = data['total_sales']
                net_payout = data['total_payout']
                prod_count = len(data['products'])
                msg = (
                    f"Dear {vendor.name}, your daily sales summary for {date_str_formatted} at ExiDash: "
                    f"Total Units Sold: {total_qty} across {prod_count} product(s). "
                    f"Gross Sales: Rs.{gross_sales:.2f}. "
                    f"Net Payout: Rs.{net_payout:.2f}. "
                    f"Detailed report available in your vendor ledger. - Team ExiDash"
                )
                self.stdout.write(self.style.SUCCESS(f"\n[DRY-RUN SMS to {vendor.phone} ({vendor.name})]:"))
                self.stdout.write(msg)
        else:
            sent_count = send_daily_vendor_sales_digest_task(target_date_str=target_date.isoformat())
            self.stdout.write(self.style.SUCCESS(f"Successfully processed daily digest! Messages sent to {sent_count} vendor(s)."))
