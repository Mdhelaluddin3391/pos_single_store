import time

from django.core.cache import cache
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import InvalidToken


REVOKED_BEFORE_KEY_PREFIX = 'user_tokens_revoked_before:'
REVOKED_TTL_SECONDS = 60 * 60 * 24 * 8  # 8 days (> refresh token lifetime)


def revoke_user_sessions(user, *, revoke_store_devices=True, reason='session_revoked'):
    """
    Immediately revoke all active JWT access tokens (via Redis iat cutoff),
    blacklist all Outstanding refresh tokens, and optionally revoke paired
    Store Companion App devices for this user.
    """
    if not user or not getattr(user, 'id', None):
        return 0

    now_ts = int(time.time())
    try:
        cache.set(f'{REVOKED_BEFORE_KEY_PREFIX}{user.id}', now_ts, timeout=REVOKED_TTL_SECONDS)
    except Exception:
        pass

    revoked_tokens = 0
    try:
        from rest_framework_simplejwt.token_blacklist.models import OutstandingToken, BlacklistedToken
        for ot in OutstandingToken.objects.filter(user=user):
            _, created = BlacklistedToken.objects.get_or_create(token=ot)
            if created:
                revoked_tokens += 1
    except Exception:
        pass

    if revoke_store_devices:
        try:
            from users.models import StoreAppDevice
            StoreAppDevice.objects.filter(user=user, is_active=True).update(is_active=False)
        except Exception:
            pass

    return revoked_tokens


class RevocationAwareJWTAuthentication(JWTAuthentication):
    """
    Drop-in SimpleJWT authenticator that enforces instant Redis-backed token
    revocation when an admin suspends, demotes, deletes, or resets a user's
    password (or when a user triggers Logout All Devices).
    """

    def get_user(self, validated_token):
        user = super().get_user(validated_token)
        if not user or not getattr(user, 'is_active', False):
            raise InvalidToken('User account is inactive or suspended.')

        try:
            revoked_before = cache.get(f'{REVOKED_BEFORE_KEY_PREFIX}{user.id}')
        except Exception:
            revoked_before = None

        if revoked_before is not None:
            try:
                token_iat = int(validated_token.get('iat') or 0)
                if token_iat <= int(revoked_before):
                    raise InvalidToken('Session has been revoked. Please sign in again.')
            except InvalidToken:
                raise
            except Exception:
                pass
        return user
