import logging

from django.core.cache import cache
from django.db import connection
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers, status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

logger = logging.getLogger(__name__)

_health_response = inline_serializer(
    name="HealthResponse",
    fields={
        "status": serializers.CharField(),
        "checks": serializers.DictField(child=serializers.CharField(), required=False),
    },
)


class HealthCheckView(APIView):
    """Liveness probe: the process is up and serving requests. Touches no dependencies."""

    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = []

    @extend_schema(responses={200: _health_response}, tags=["health"])
    def get(self, request):
        return Response({"status": "ok"})


class ReadinessCheckView(APIView):
    """Readiness probe: dependencies (database, cache) are reachable."""

    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = []

    @extend_schema(responses={200: _health_response, 503: _health_response}, tags=["health"])
    def get(self, request):
        checks = {"database": self._check_database(), "cache": self._check_cache()}
        healthy = all(result == "ok" for result in checks.values())
        return Response(
            {"status": "ok" if healthy else "unavailable", "checks": checks},
            status=status.HTTP_200_OK if healthy else status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    @staticmethod
    def _check_database() -> str:
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
                cursor.fetchone()
        except Exception:
            # Details go to the logs only; the response never leaks connection info.
            logger.exception("Readiness check failed: database")
            return "error"
        return "ok"

    @staticmethod
    def _check_cache() -> str:
        try:
            cache.set("health:ping", "pong", timeout=5)
            if cache.get("health:ping") != "pong":
                raise RuntimeError("cache round-trip returned an unexpected value")
        except Exception:
            logger.exception("Readiness check failed: cache")
            return "error"
        return "ok"
