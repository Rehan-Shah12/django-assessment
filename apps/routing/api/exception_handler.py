"""Single error envelope for every API error: {"error": {"code", "message", "details"?}}."""

import logging

from rest_framework import exceptions
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler

from apps.routing.exceptions import RoutePlanningError

logger = logging.getLogger(__name__)


def api_exception_handler(exc, context):
    if isinstance(exc, RoutePlanningError):
        if exc.status_code >= 500:
            logger.warning("Route planning failed: %s", exc.code)
        return Response(
            {"error": {"code": exc.code, "message": exc.message}}, status=exc.status_code
        )

    response = drf_exception_handler(exc, context)
    if response is None:
        return None  # Unhandled -> Django's 500 handler (no details leaked when DEBUG=False).

    if isinstance(exc, exceptions.ValidationError):
        error = {
            "code": "invalid_request",
            "message": "One or more request parameters are invalid.",
            "details": response.data,
        }
    else:
        detail = getattr(exc, "detail", None)
        error = {
            "code": getattr(detail, "code", None) or getattr(exc, "default_code", "error"),
            "message": str(detail) if detail is not None else str(exc),
        }
    response.data = {"error": error}
    return response
