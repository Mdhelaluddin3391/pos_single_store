import logging
import time
import uuid
from django.http import JsonResponse

logger = logging.getLogger(__name__)


class GlobalExceptionMiddleware:
    """
    Catches unhandled exceptions from non-DRF views and returns JSON 500 responses.
    DRF views are skipped here because they have their own exception handler
    (core.exceptions.custom_exception_handler) registered via REST_FRAMEWORK settings.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        return response

    def process_exception(self, request, exception):
        # Skip if this is a DRF API path — DRF's own exception handler deals with it.
        # Returning None here lets Django continue to other exception handlers.
        if request.path.startswith('/api/'):
            return None

        # Do not convert standard HTTP exceptions (like 404 or 403) into 500 errors
        from django.http import Http404
        from django.core.exceptions import PermissionDenied
        if isinstance(exception, (Http404, PermissionDenied)):
            return None

        logger.error(
            "Unhandled exception on [%s %s]: %s",
            request.method, request.path, exception,
            exc_info=True,
        )
        from django.conf import settings
        err_msg = str(exception) if settings.DEBUG else 'An unexpected internal server error occurred.'
        response_data = {
            'error': err_msg,
            'detail': err_msg,
            'details': err_msg,
        }
        return JsonResponse(response_data, status=500)


class NoCacheMiddleware:
    """
    Ensures transactional, private, and mutation APIs are never cached,
    while allowing public catalog endpoints and explicitly cached responses
    to utilize client-side & CDN HTTP caching for high speed & low latency.
    """
    # Sensitive or mutating routes that must strictly never be cached
    NO_CACHE_PREFIXES = (
        '/api/auth/',
        '/api/orders/',
        '/api/pos/',
        '/api/accounting/',
        '/api/saas/',
        '/api/store/',
        '/api/delivery/',
        '/api/admin/',
        '/api/inventory/',
        '/api/vendors/',
        '/api/fmcg/',
        '/api/skus/',
        '/api/core/health/',
        '/api/health/',
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        
        # If the view already explicitly set a Cache-Control header (e.g. public, max-age=300), preserve it
        if 'Cache-Control' in response:
            return response

        path = request.path
        if any(path.startswith(prefix) for prefix in self.NO_CACHE_PREFIXES) or request.method not in ('GET', 'HEAD'):
            response['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
            response['Pragma'] = 'no-cache'
            response['Expires'] = '0'
        elif path.startswith('/api/'):
            # Public catalog read routes: allow conditional caching / revalidation
            response['Cache-Control'] = 'public, max-age=60, stale-while-revalidate=120'
            
        return response


class RequestIDMiddleware:
    """
    Injects a unique UUID4 `X-Request-ID` header into every request and response
    for distributed tracing and log correlation.

    If the upstream client / load-balancer already sends an `X-Request-ID` header
    that value is reused; otherwise a fresh UUID is generated.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request_id = (
            request.headers.get('X-Request-Id')
            or request.META.get('HTTP_X_REQUEST_ID')
            or str(uuid.uuid4())
        )
        # Attach to request so views/serializers can reference it.
        request.request_id = request_id

        response = self.get_response(request)
        response['X-Request-ID'] = request_id
        return response


class RequestTimingMiddleware:
    """
    Adds an `X-Response-Time` header (in milliseconds, 2 decimal places) to every
    response so clients and monitoring tools can observe server-side latency.
    Only active on /api/ paths to avoid measuring Django admin/static overhead.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        start = time.monotonic()
        response = self.get_response(request)
        if request.path.startswith('/api/'):
            elapsed_ms = (time.monotonic() - start) * 1000
            response['X-Response-Time'] = f"{elapsed_ms:.2f}ms"
        return response
