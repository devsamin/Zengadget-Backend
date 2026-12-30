"""Settings for the automated test suite (pytest)."""

import os

# Tests must run without a .env file; real env vars (e.g. in CI) still take precedence.
os.environ.setdefault("DJANGO_SECRET_KEY", "test-only-secret-key-not-used-anywhere-else-0123456789")

from django.core.exceptions import ImproperlyConfigured  # noqa: E402

from .base import *  # noqa: E402, F403

# Safety net: pytest creates and DROPS a test database. Never let it touch a remote/real one
# (e.g. the Neon DATABASE_URL from .env). Run tests with `docker compose run --rm test`.
_db_host = DATABASES["default"].get("HOST") or ""  # noqa: F405
if _db_host not in {"localhost", "127.0.0.1", "db-test", "db", "postgres"}:
    raise ImproperlyConfigured(
        "Refusing to run tests against a non-local database host. "
        "Use `docker compose run --rm test` (it blanks DATABASE_URL)."
    )

DEBUG = False
ALLOWED_HOSTS = ["testserver", "localhost"]

# Fast hashing keeps the suite quick; never use this outside tests.
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}

# Run tasks inline and surface their errors in tests.
CELERY_ENABLED = False
CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True

REQUIRE_EMAIL_VERIFICATION = True
API_DOCS_ENABLED = True
LOGGING["root"]["level"] = "WARNING"  # noqa: F405

CLOUDINARY_CLOUD_NAME = "test-cloud"
CLOUDINARY_API_KEY = "test-key"
CLOUDINARY_API_SECRET = "test-secret"  # noqa: S105
SSLCOMMERZ_STORE_ID = "teststore"
SSLCOMMERZ_STORE_PASSWORD = "test-password"  # noqa: S105
SSLCOMMERZ_SANDBOX = True
FRONTEND_URL = "http://frontend.test"
BACKEND_URL = "http://api.test"
STORE_NOTIFY_EMAILS = ["owner@zengadget.test"]
# The assistant tests use fake models; a real key must never be used here.
GEMINI_API_KEY = "test-key"
TAVILY_API_KEY = "test-key"
ASSISTANT_ENABLED = True
ASSISTANT_DAILY_LIMIT = 1000

# Pin values the tests rely on so a developer's .env can't change test behaviour.
OTP_LENGTH = 6
OTP_EXPIRY_MINUTES = 10
OTP_MAX_ATTEMPTS = 5
STAFF_INVITE_EXPIRY_HOURS = 48
OTP_RESEND_COOLDOWN_SECONDS = 60
LOW_STOCK_THRESHOLD = 8
REST_FRAMEWORK = {
    **REST_FRAMEWORK,  # noqa: F405
    "PAGE_SIZE": 12,
    "DEFAULT_THROTTLE_RATES": {
        **REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"],  # noqa: F405
        "anon": "10000/hour",
        "user": "10000/hour",
        "auth_login": "5/min",
        "auth_register": "10/hour",
        "auth_otp": "10/hour",
        "auth_password": "10/hour",
        "checkout": "1000/hour",
        "order_track": "1000/hour",
        "newsletter": "1000/hour",
        "contact": "1000/hour",
        "review": "1000/hour",
        "coupon": "1000/hour",
        "upload": "1000/hour",
        "assistant": "1000/hour",
    },
    "NUM_PROXIES": None,
}
