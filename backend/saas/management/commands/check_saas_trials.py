from django.core.management.base import BaseCommand
from saas.notifications import sync_subscription_expiry_notifications


class Command(BaseCommand):
    help = 'Scan tenant trials & subscriptions and create expiry alerts for the ExiDash Company Console.'

    def add_arguments(self, parser):
        parser.add_argument('--no-email', action='store_true', help='Skip sending SMTP email reminders.')

    def handle(self, *args, **options):
        created = sync_subscription_expiry_notifications(send_email=not options.get('no_email'))
        self.stdout.write(self.style.SUCCESS(f'Checked SaaS subscriptions — created {created} new alert(s).'))
