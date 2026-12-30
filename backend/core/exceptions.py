import logging
from django.conf import settings
from rest_framework.views import exception_handler
from rest_framework.response import Response
from rest_framework import status

logger = logging.getLogger(__name__)


def custom_exception_handler(exc, context):
    """
    Standardizes error responses across all DRF views.
    Ensures that uncaught exceptions return structured JSON rather than HTML 500 pages,
    preventing mobile and web frontend clients from crashing on JSON parse errors.

    Handles additional Django core exceptions that DRF does not cover by default:
      - django.core.exceptions.ValidationError  → 400 Bad Request
      - django.db.IntegrityError                → 409 Conflict
      - django.core.exceptions.ObjectDoesNotExist → 404 Not Found
      - PermissionError (Python built-in)       → 403 Forbidden
    """
    import django.core.exceptions as django_exc
    import django.db as django_db

    # Map unhandled Django/Python exceptions to DRF-compatible HTTP responses BEFORE
    # calling the default DRF handler (which would leave them as None).
    if isinstance(exc, django_exc.ValidationError):
        # Django ValidationError carries messages in exc.message_dict or exc.messages
        try:
            detail = exc.message_dict
        except AttributeError:
            detail = exc.messages if hasattr(exc, 'messages') else str(exc)
        return Response(
            {'error': 'Validation error.', 'detail': detail},
            status=status.HTTP_400_BAD_REQUEST,
        )

    if isinstance(exc, django_db.IntegrityError):
        return Response(
            {
                'error': 'A database integrity constraint was violated.',
                'detail': str(exc) if settings.DEBUG else 'Conflict with existing database record.',
            },
            status=status.HTTP_409_CONFLICT,
        )

    if isinstance(exc, django_exc.ObjectDoesNotExist):
        return Response(
            {
                'error': 'The requested resource was not found.',
                'detail': str(exc) if settings.DEBUG else 'Requested record does not exist.',
            },
            status=status.HTTP_404_NOT_FOUND,
        )

    if isinstance(exc, PermissionError):
        return Response(
            {
                'error': 'Permission denied.',
                'detail': str(exc) if settings.DEBUG else 'You do not have permission to perform this action.',
            },
            status=status.HTTP_403_FORBIDDEN,
        )

    # Let DRF handle standard API exceptions first (Validation, NotAuthenticated, etc.)
    response = exception_handler(exc, context)

    if response is not None:
        if isinstance(response.data, dict):
            if 'detail' in response.data and 'error' not in response.data:
                response.data['error'] = response.data['detail']
            elif 'error' not in response.data and len(response.data) > 0:
                first_val = next(iter(response.data.values()))
                if isinstance(first_val, list) and len(first_val) > 0:
                    response.data['error'] = str(first_val[0])
                elif isinstance(first_val, str):
                    response.data['error'] = first_val
        elif isinstance(response.data, list):
            first_err = response.data[0] if response.data else 'Validation error'
            response.data = {
                'error': str(first_err),
                'detail': str(first_err),
                'errors': response.data,
            }
        return response

    # If response is None, it is an uncaught Python exception
    view_obj = context.get('view')
    view_name = view_obj.__class__.__name__ if view_obj else 'UnknownView'
    request_obj = context.get('request')
    req_method = getattr(request_obj, 'method', 'UNKNOWN')
    req_path = getattr(request_obj, 'path', 'UNKNOWN')
    logger.exception(
        "Unhandled Server Exception in %s [%s %s]: %s",
        view_name, req_method, req_path, exc,
        exc_info=exc,
    )

    error_message = str(exc) if settings.DEBUG else 'An unexpected internal server error occurred.'
    return Response(
        {
            'error': error_message,
            'detail': error_message,
        },
        status=status.HTTP_500_INTERNAL_SERVER_ERROR,
    )
