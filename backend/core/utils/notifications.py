import os
import logging
import requests
from django.conf import settings

logger = logging.getLogger(__name__)

def clean_indian_phone(phone):
    """Normalize phone to standard 10-digit Indian mobile number."""
    if not phone:
        return ""
    digits = "".join(filter(str.isdigit, str(phone)))
    if len(digits) == 12 and digits.startswith("91"):
        return digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        return digits[1:]
    return digits


def send_sms_otp_sync(phone, otp):
    """
    Synchronous worker method for sending OTPs.
    Supports development simulation and pluggable production gateways (Msg91, Twilio, Fast2SMS).
    """
    clean_phone = clean_indian_phone(phone)
    if not clean_phone:
        logger.warning(f"Invalid phone number provided for OTP: {phone}")
        return False

    if settings.DEBUG or getattr(settings, 'TEST_MODE', False):
        logger.info(f"[DEV/TEST OTP SIMULATION] To: {clean_phone}, OTP: {otp}")
        return True

    sms_api_key = os.environ.get('SMS_API_KEY', '').strip()
    msg91_auth_key = os.environ.get('MSG91_AUTH_KEY', '').strip()

    # 1. Msg91 Integration (Industry Standard for India)
    if msg91_auth_key:
        try:
            template_id = os.environ.get('MSG91_OTP_TEMPLATE_ID', '')
            url = f"https://control.msg91.com/api/v5/otp?template_id={template_id}&mobile=91{clean_phone}&otp={otp}"
            res = requests.get(url, headers={'authkey': msg91_auth_key}, timeout=5)
            return res.ok
        except Exception as e:
            logger.error(f"Msg91 SMS delivery failed: {e}")
            return False

    # 2. Generic HTTP SMS Gateway (Fast2SMS / Custom)
    if sms_api_key:
        try:
            url = "https://www.fast2sms.com/dev/bulkV2"
            payload = {
                'variables_values': str(otp),
                'route': 'otp',
                'numbers': clean_phone,
            }
            headers = {'authorization': sms_api_key}
            res = requests.post(url, data=payload, headers=headers, timeout=5)
            return res.ok
        except Exception as e:
            logger.error(f"Generic SMS Gateway delivery failed: {e}")
            return False

    # 3. Fallback when in production without configured SMS gateway
    logger.warning(
        f"[SMS GATEWAY NOT CONFIGURED] Cannot send live OTP to {clean_phone}. "
        "Set MSG91_AUTH_KEY or SMS_API_KEY in backend/.env for live delivery."
    )
    return False


def send_sms_otp(phone, otp):
    """
    Public entry point for sending SMS OTPs.
    Attempts asynchronous dispatch via Celery for instant sub-20ms HTTP response.
    Falls back to synchronous execution if Celery is not available.
    """
    try:
        from core.tasks import send_sms_otp_task
        send_sms_otp_task.delay(phone, otp)
        return True
    except Exception as e:
        logger.debug(f"Celery dispatch unavailable ({e}), falling back to direct send.")
        return send_sms_otp_sync(phone, otp)


def send_sms_message_sync(phone, message):
    """
    Synchronous worker method for sending transactional SMS notifications
    (Vendor Alerts, Daily Digests, Inbound Confirmations).
    Supports development simulation and pluggable production gateways.
    """
    clean_phone = clean_indian_phone(phone)
    if not clean_phone:
        logger.warning(f"Invalid phone number provided for SMS: {phone}")
        return False

    if settings.DEBUG or getattr(settings, 'TEST_MODE', False):
        logger.info(f"[DEV/TEST SMS SIMULATION] To: {clean_phone}, Message: {message}")
        return True

    sms_api_key = os.environ.get('SMS_API_KEY', '').strip()
    msg91_auth_key = os.environ.get('MSG91_AUTH_KEY', '').strip()

    # 1. Msg91 Flow (Transactional SMS)
    if msg91_auth_key:
        try:
            flow_id = os.environ.get('MSG91_FLOW_ID', '')
            if flow_id:
                url = "https://control.msg91.com/api/v5/flow/"
                payload = {
                    "template_id": flow_id,
                    "short_url": "0",
                    "recipients": [{"mobiles": f"91{clean_phone}", "message": message}]
                }
                res = requests.post(url, json=payload, headers={'authkey': msg91_auth_key, 'Content-Type': 'application/json'}, timeout=5)
                return res.ok
            else:
                url = f"https://control.msg91.com/api/v5/otp?template_id={os.environ.get('MSG91_OTP_TEMPLATE_ID', '')}&mobile=91{clean_phone}&otp={message}"
                res = requests.get(url, headers={'authkey': msg91_auth_key}, timeout=5)
                return res.ok
        except Exception as e:
            logger.error(f"Msg91 transactional SMS failed: {e}")
            return False

    # 2. Fast2SMS Quick / Transactional Route
    if sms_api_key:
        try:
            url = "https://www.fast2sms.com/dev/bulkV2"
            payload = {
                'message': message,
                'route': 'q',
                'language': 'english',
                'flash': 0,
                'numbers': clean_phone,
            }
            headers = {'authorization': sms_api_key}
            res = requests.post(url, data=payload, headers=headers, timeout=5)
            return res.ok
        except Exception as e:
            logger.error(f"Fast2SMS message delivery failed: {e}")
            return False

    logger.warning(
        f"[SMS GATEWAY NOT CONFIGURED] SMS for {clean_phone}: {message}. "
        "Set MSG91_AUTH_KEY or SMS_API_KEY in backend/.env for live delivery."
    )
    return True
