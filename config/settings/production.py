"""Production settings. Every value must come from the environment."""

from django.core.exceptions import ImproperlyConfigured

from utils.settings_validation import validate_production_database, validate_production_settings

from .base import *  # noqa: F403
from .base import DATABASES, MIDDLEWARE, STORAGES, env

IS_PRODUCTION = True
DEBUG = False

# --- HTTPS / security headers -------------------------------------------------------------
# The app is expected to run behind a TLS-terminating proxy that sets X-Forwarded-Proto.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = env.bool("DJANGO_SECURE_SSL_REDIRECT", default=True)
# Health probes usually hit the container directly over plain HTTP.
SECURE_REDIRECT_EXEMPT = [r"^api/health/"]
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SESSION_COOKIE_HTTPONLY = True
SECURE_HSTS_SECONDS = env.int("DJANGO_SECURE_HSTS_SECONDS", default=60 * 60 * 24 * 365)
SECURE_HSTS_INCLUDE_SUBDOMAINS = env.bool("DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS", default=True)
SECURE_HSTS_PRELOAD = env.bool("DJANGO_SECURE_HSTS_PRELOAD", default=False)
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"

# --- Static files (served by WhiteNoise with hashed, compressed filenames) ---------------
_security_index = MIDDLEWARE.index("django.middleware.security.SecurityMiddleware")
MIDDLEWARE = [
    *MIDDLEWARE[: _security_index + 1],
    "whitenoise.middleware.WhiteNoiseMiddleware",
    *MIDDLEWARE[_security_index + 1 :],
]
STORAGES = {
    **STORAGES,
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

# --- API docs are opt-in in production ----------------------------------------------------
API_DOCS_ENABLED = env.bool("API_DOCS_ENABLED", default=False)

# --- Logging --------------------------------------------------------------------------------
LOGGING["handlers"]["console"]["formatter"] = env("LOG_FORMAT", default="json")  # noqa: F405

# --- Fail fast on unsafe configuration (messages never include secret values) ----------
_errors = [
    *validate_production_settings(globals()),
    *validate_production_database(DATABASES["default"], url_is_set=bool(env("DATABASE_URL", default=""))),
]
if _errors:
    raise ImproperlyConfigured("Unsafe production configuration:\n- " + "\n- ".join(_errors))
