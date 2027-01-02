"""
Server-side WhatsApp Business API integration service.
Supports Meta WhatsApp Cloud API, Interakt API, and Custom HTTP Webhook providers.
Strictly API-only (never generates or relies on manual wa.me browser redirects).
"""
import calendar
import logging
import re

import requests
from django.utils import timezone

logger = logging.getLogger(__name__)


def normalize_whatsapp_phone(raw_phone):
    """Return international digits-only mobile number (91XXXXXXXXXX for 10-digit Indian numbers)."""
    if not raw_phone:
        return ''
    digits = re.sub(r'\D', '', str(raw_phone))
    if len(digits) == 10:
        if digits == '0000000000':
            return ''
        return f'91{digits}'
    if len(digits) == 11 and digits.startswith('0'):
        digits = digits[1:]
        if digits == '0000000000':
            return ''
        return f'91{digits}'
    if len(digits) >= 11:
        return digits
    return ''


def is_store_whatsapp_configured(store):
    """True when the store has WhatsApp API enabled with required credentials."""
    if not store or not getattr(store, 'whatsapp_api_enabled', False):
        return False
    provider = (getattr(store, 'whatsapp_provider', 'META_CLOUD') or 'META_CLOUD').upper()
    token = (getattr(store, 'whatsapp_api_token', '') or '').strip()
    api_url = (getattr(store, 'whatsapp_api_url', '') or '').strip()
    phone_id = (getattr(store, 'whatsapp_phone_number_id', '') or '').strip()

    if provider == 'META_CLOUD':
        return bool(token and phone_id)
    if provider == 'INTERAKT':
        return bool(token)
    if provider == 'GENERIC_WEBHOOK':
        return bool(api_url)
    return False


def mask_whatsapp_token(token):
    t = (token or '').strip()
    if not t:
        return ''
    if len(t) <= 4:
        return '••••'
    return f'••••{t[-4:]}'


def is_store_in_paylater_alert_window(store, now_dt=None):
    """
    Check if current local IST date & time falls inside the store's configured
    Pay Later monthly automated alert window.
    """
    if not store or not getattr(store, 'paylater_alert_enabled', False):
        return False
    if not is_store_whatsapp_configured(store):
        return False

    local_now = timezone.localtime(now_dt or timezone.now())
    last_day = calendar.monthrange(local_now.year, local_now.month)[1]
    start_day = max(1, min(int(getattr(store, 'paylater_alert_start_day', 25) or 25), last_day))
    end_day = max(start_day, min(int(getattr(store, 'paylater_alert_end_day', 30) or 30), last_day))

    if not (start_day <= local_now.day <= end_day):
        return False

    start_time = getattr(store, 'paylater_alert_start_time', None)
    end_time = getattr(store, 'paylater_alert_end_time', None)
    cur_t = local_now.time()
    if start_time and end_time:
        return start_time <= cur_t <= end_time
    if start_time:
        return cur_t >= start_time
    if end_time:
        return cur_t <= end_time
    return True


def send_whatsapp_message(
    store,
    phone,
    text_message,
    template_name='',
    template_params=None,
    timeout=12,
):
    """
    Dispatch a message via the store's configured WhatsApp Business API.
    Returns dict: {'sent': bool, 'status': str, 'provider_message_id': str|None, 'error': str|None}
    """
    if not store:
        return {'sent': False, 'status': 'NOT_CONFIGURED', 'provider_message_id': None, 'error': 'Store is required.'}

    if not getattr(store, 'whatsapp_api_enabled', False):
        return {
            'sent': False,
            'status': 'NOT_CONFIGURED',
            'provider_message_id': None,
            'error': 'WhatsApp API is disabled. Enable and configure it in Settings -> WhatsApp API & Alerts.',
        }

    if not is_store_whatsapp_configured(store):
        return {
            'sent': False,
            'status': 'NOT_CONFIGURED',
            'provider_message_id': None,
            'error': 'WhatsApp API credentials are incomplete. Please update Settings -> WhatsApp API & Alerts.',
        }

    to_phone = normalize_whatsapp_phone(phone)
    if not to_phone:
        return {
            'sent': False,
            'status': 'FAILED',
            'provider_message_id': None,
            'error': f'Invalid customer mobile number: {phone}',
        }

    provider = (getattr(store, 'whatsapp_provider', 'META_CLOUD') or 'META_CLOUD').upper()
    token = (getattr(store, 'whatsapp_api_token', '') or '').strip()
    api_url = (getattr(store, 'whatsapp_api_url', '') or '').strip().rstrip('/')
    phone_id = (getattr(store, 'whatsapp_phone_number_id', '') or '').strip()
    tpl_name = (template_name or '').strip()
    params_list = [str(p) for p in (template_params or [])]

    from core.utils.security import validate_safe_external_url

    try:
        if provider == 'META_CLOUD':
            base = 'https://graph.facebook.com/v20.0'
            url = f'{base}/{phone_id}/messages'
            headers = {
                'Authorization': f'Bearer {token}',
                'Content-Type': 'application/json',
            }
            if tpl_name:
                components = []
                if params_list:
                    components.append({
                        'type': 'body',
                        'parameters': [{'type': 'text', 'text': p} for p in params_list],
                    })
                payload = {
                    'messaging_product': 'whatsapp',
                    'to': to_phone,
                    'type': 'template',
                    'template': {
                        'name': tpl_name,
                        'language': {'code': 'en'},
                        **({'components': components} if components else {}),
                    },
                }
            else:
                payload = {
                    'messaging_product': 'whatsapp',
                    'recipient_type': 'individual',
                    'to': to_phone,
                    'type': 'text',
                    'text': {'preview_url': True, 'body': text_message},
                }
            resp = requests.post(url, json=payload, headers=headers, timeout=timeout, allow_redirects=False)

        elif provider == 'INTERAKT':
            url = 'https://api.interakt.ai/v1/public/message/'
            headers = {
                'Authorization': f'Basic {token}',
                'Content-Type': 'application/json',
            }
            national_num = to_phone[-10:] if len(to_phone) > 10 else to_phone
            country_code = f'+{to_phone[:-10]}' if len(to_phone) > 10 else '+91'
            if tpl_name:
                payload = {
                    'countryCode': country_code,
                    'phoneNumber': national_num,
                    'type': 'Template',
                    'template': {
                        'name': tpl_name,
                        'languageCode': 'en',
                        **({'bodyValues': params_list} if params_list else {}),
                    },
                }
            else:
                payload = {
                    'countryCode': country_code,
                    'phoneNumber': national_num,
                    'type': 'Text',
                    'data': {'message': text_message},
                }
            resp = requests.post(url, json=payload, headers=headers, timeout=timeout, allow_redirects=False)

        elif provider == 'GENERIC_WEBHOOK':
            ok_url, url_err = validate_safe_external_url(api_url, require_https=True)
            if not ok_url:
                return {
                    'sent': False,
                    'status': 'FAILED',
                    'provider_message_id': None,
                    'error': f'Blocked unsafe webhook URL: {url_err}',
                }
            headers = {'Content-Type': 'application/json'}
            if token:
                headers['Authorization'] = f'Bearer {token}'
            payload = {
                'to': to_phone,
                'message': text_message,
                'template_name': tpl_name or None,
                'template_params': params_list,
                'store_id': store.id,
                'store_name': store.pos_display_name or store.name,
            }
            resp = requests.post(api_url, json=payload, headers=headers, timeout=timeout, allow_redirects=False)

        else:
            return {
                'sent': False,
                'status': 'FAILED',
                'provider_message_id': None,
                'error': f'Unsupported WhatsApp provider: {provider}',
            }

        if 200 <= resp.status_code < 300:
            msg_id = None
            try:
                body = resp.json()
                msg_id = (
                    (body.get('messages') or [{}])[0].get('id')
                    or body.get('id')
                    or body.get('message_id')
                )
            except Exception:
                pass
            return {
                'sent': True,
                'status': 'SENT',
                'provider_message_id': str(msg_id) if msg_id else None,
                'error': None,
            }

        err_detail = ''
        try:
            err_json = resp.json()
            err_detail = (
                (err_json.get('error') or {}).get('message')
                if isinstance(err_json.get('error'), dict)
                else str(err_json.get('error') or err_json.get('message') or resp.text[:240])
            )
        except Exception:
            err_detail = resp.text[:240]

        logger.warning(f'WhatsApp API dispatch failed for Store #{store.id} ({provider}): HTTP {resp.status_code} {err_detail}')
        return {
            'sent': False,
            'status': 'FAILED',
            'provider_message_id': None,
            'error': f'WhatsApp API HTTP {resp.status_code}: {err_detail}',
        }
    except Exception as exc:
        logger.error(f'WhatsApp API exception for Store #{store.id} ({provider}): {exc}')
        return {
            'sent': False,
            'status': 'FAILED',
            'provider_message_id': None,
            'error': str(exc),
        }
