from django.core.management.base import BaseCommand
from saas.lifecycle import run_inactive_purge_cycle


class Command(BaseCommand):
    help = 'Warn (Day 165) and safely archive+purge (Day 180) unpaid inactive SaaS tenants.'

    def add_arguments(self, parser):
        parser.add_argument('--execute', action='store_true', help='Actually purge eligible tenants (default is dry-run).')

    def handle(self, *args, **options):
        dry_run = not options['execute']
        res = run_inactive_purge_cycle(dry_run=dry_run, send_email=not dry_run)
        self.stdout.write(self.style.SUCCESS(f'Inactive tenant cycle result (dry_run={dry_run}): {res}'))
