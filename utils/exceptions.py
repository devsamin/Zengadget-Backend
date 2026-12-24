"""
Centralized API error handling.

Every error response has the same shape:

    {
        "error": {
            "code": "validation_error",
            "message": "Invalid input.",
            "details": {"email": ["This field is required."]}
        }
    }

`details` is only present when there is field-level information to report.
"""

import logging

from django.conf import settings
from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.core.exceptions import ValidationError as DjangoValidationError
from django.http import Http404, JsonResponse
from rest_framework import exceptions, status
from rest_framework.response import Response
from rest_framework.serializers import as_serializer_error
from rest_framework.views import exception_handler as drf_exception_handler

logger = logging.getLogger(__name__)


class Conflict(exceptions.APIException):
    """409: the request is valid but clashes with the current state (e.g. deleting a used brand)."""

    status_code = status.HTTP_409_CONFLICT
    default_detail = "This action conflicts with the current state of the resource."
    default_code = "conflict"


def error_payload(code: str, message: str, details=None) -> dict:
    error = {"code": code, "message": message}
    if details:
        error["details"] = details
    return {"error": error}


def _normalize(exc: Exception) -> Exception:
    """Translate Django exceptions into their DRF equivalents."""
    if isinstance(exc, DjangoValidationError):
        return exceptions.ValidationError(detail=as_serializer_error(exc))
    if isinstance(exc, Http404):
        return exceptions.NotFound()
    if isinstance(exc, DjangoPermissionDenied):
        return exceptions.PermissionDenied()
    return exc


def api_exception_handler(exc, context):
    exc = _normalize(exc)
    response = drf_exception_handler(exc, context)

    if response is None:
        # Unhandled exception: let Django render its debug page while developing.
        if settings.DEBUG:
            return None
        view = context.get("view")
        logger.exception("Unhandled API exception in %s", view.__class__.__name__ if view else "-")
        return Response(
            error_payload("server_error", "An unexpected error occurred."),
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    if isinstance(exc, exceptions.ValidationError):
        details = exc.detail if isinstance(exc.detail, dict) else {"non_field_errors": exc.detail}
        response.data = error_payload("validation_error", "Invalid input.", details)
        return response

    if isinstance(exc, exceptions.APIException):
        detail = exc.detail
        # SimpleJWT's InvalidToken carries {"detail", "code", "messages"}.
        if isinstance(detail, dict):
            code = str(detail.get("code") or exc.default_code)
            message = str(detail.get("detail") or exc.default_detail)
        else:
            code = getattr(detail, "code", None) or exc.default_code
            message = str(detail)
        details = {"retry_after": exc.wait} if isinstance(exc, exceptions.Throttled) else None
        response.data = error_payload(code, message, details)

    return response


def json_page_not_found(request, exception=None):
    return JsonResponse(error_payload("not_found", "Not found."), status=404)


def json_server_error(request):
    return JsonResponse(error_payload("server_error", "An unexpected error occurred."), status=500)
