"""Settings for the automated test suite (pytest)."""

import os

# Tests must run without a .env file; real env vars (e.g. in CI) still take precedence.
os.environ.setdefault("DJANGO_SECRET_KEY", "test-only-secret-key-not-used-anywhere-else-0123456789")

from .base import *  # noqa: E402, F403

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

# Pin values the tests rely on so a developer's .env can't change test behaviour.
OTP_LENGTH = 6
OTP_EXPIRY_MINUTES = 10
OTP_MAX_ATTEMPTS = 5
OTP_RESEND_COOLDOWN_SECONDS = 60
REST_FRAMEWORK = {
    **REST_FRAMEWORK,  # noqa: F405
    "DEFAULT_THROTTLE_RATES": {
        "anon": "1000/hour",
        "user": "1000/hour",
        "auth_login": "5/min",
        "auth_register": "10/hour",
        "auth_otp": "10/hour",
        "auth_password": "10/hour",
    },
    "NUM_PROXIES": None,
}
