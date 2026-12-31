from django.core.management.base import BaseCommand
from orders.models import PosCustomer
import logging

logger = logging.getLogger(__name__)

class Command(BaseCommand):
    help = 'Send Pay Later SMS Reminders to customers with outstanding balance'

    def handle(self, *args, **kwargs):
        # This should typically be run by a cron job on the 3rd or 4th of every month
        customers_with_dues = PosCustomer.objects.filter(total_due__gt=0)
        
        count = 0
        for customer in customers_with_dues:
            name = str(customer.name or '').strip()
            phone = str(customer.phone or '').strip()
            import re
            clean_name = re.sub(r'[\s\-\(\)\+]', '', name)
            if clean_name.isdigit() and len(clean_name) >= 7 and bool(re.search(r'[a-zA-Z\u0900-\u097F]', phone)):
                name, phone = phone, name

            # Here you would integrate with your SMS provider (Twilio, MSG91, Textlocal, etc.)
            # Example message:
            message = (f"Dear {name}, your total outstanding balance is Rs. {customer.total_due}. "
                       f"Please settle your Pay Later balance at your convenience. Thank you for shopping with us!")
            
            # mock sending SMS
            self.stdout.write(self.style.SUCCESS(f"Sending SMS to {phone}: {message}"))
            # sms_provider.send(customer.phone, message)
            
            count += 1
            
        self.stdout.write(self.style.SUCCESS(f'Successfully sent reminders to {count} customers.'))
