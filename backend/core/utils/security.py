"""Shared security helpers: SSRF-safe URL validation, CSV formula sanitization, and client IP extraction."""
import ipaddress
import socket
from urllib.parse import urlparse


def validate_safe_external_url(url: str, *, require_https: bool = True) -> tuple[bool, str]:
    """
    Validate that an external webhook/image/API URL is safe from SSRF:
    - Only allows https:// (or http:// when require_https=False)
    - Resolves hostname and blocks loopback, private RFC1918, link-local (169.254.169.254),
      multicast, unspecified, and reserved IP addresses.
    """
    raw = str(url or '').strip()
    if not raw:
        return True, ''
    try:
        parsed = urlparse(raw)
    except Exception:
        return False, 'Malformed URL.'
    scheme = (parsed.scheme or '').lower()
    allowed_schemes = ('https',) if require_https else ('https', 'http')
    if scheme not in allowed_schemes:
        return False, f"URL must use {' or '.join(allowed_schemes).upper()}."
    host = (parsed.hostname or '').strip().lower()
    if not host:
        return False, 'URL must include a valid hostname.'
    blocked_hosts = {'localhost', '127.0.0.1', '0.0.0.0', '::1', 'metadata.google.internal', '169.254.169.254'}
    if host in blocked_hosts or host.endswith('.local') or host.endswith('.internal'):
        return False, 'Internal/local network URLs are not allowed.'
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if scheme == 'https' else 80), type=socket.SOCK_STREAM)
    except socket.gaierror:
        return False, f'Could not resolve hostname "{host}".'
    if not infos:
        return False, f'No IP address resolved for "{host}".'
    for _fam, _type, _proto, _canon, sockaddr in infos:
        ip_str = sockaddr[0]
        try:
            ip_obj = ipaddress.ip_address(ip_str)
        except ValueError:
            return False, 'Invalid resolved IP address.'
        if (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
            or not ip_obj.is_global
        ):
            return False, 'Private or reserved network addresses are blocked for security.'
    return True, ''


def sanitize_csv_cell(val) -> str:
    """
    Neutralize Excel/LibreOffice CSV formula injection (OWASP) while preserving
    legitimate negative numbers (e.g. -125.50).
    """
    if val is None:
        return ''
    if isinstance(val, (int, float)):
        return str(val)
    s = str(val)
    if not s:
        return ''
    first = s[0]
    if first in ('=', '+', '@', '\t', '\r'):
        return "'" + s
    if first == '-':
        # Allow pure negative numeric values like -42 or -125.50
        rest = s[1:].replace(',', '').strip()
        try:
            float(rest)
            return s
        except ValueError:
            return "'" + s
    return s


def sanitize_csv_row(row) -> list:
    return [sanitize_csv_cell(v) for v in row]


def get_trusted_client_ip(request) -> str:
    """Extract client IP prioritizing Cloudflare / Nginx real-IP headers over spoofable X-Forwarded-For[0]."""
    meta = getattr(request, 'META', {}) or {}
    cf_ip = (meta.get('HTTP_CF_CONNECTING_IP') or '').strip()
    if cf_ip:
        return cf_ip[:64]
    real_ip = (meta.get('HTTP_X_REAL_IP') or '').strip()
    if real_ip:
        return real_ip[:64]
    xff = (meta.get('HTTP_X_FORWARDED_FOR') or '').strip()
    if xff:
        # Rightmost non-empty proxy hop is safer than attacker-controlled leftmost
        parts = [p.strip() for p in xff.split(',') if p.strip()]
        if parts:
            return parts[-1][:64]
    return str(meta.get('REMOTE_ADDR') or '')[:64]
