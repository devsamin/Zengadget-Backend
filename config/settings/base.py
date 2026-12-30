"""
Settings shared by every environment.

All environment-specific values are read from environment variables (optionally loaded
from a local `.env` file). Environment modules (development / production / test) import
everything from here and override only what differs.
"""

import os
from datetime import timedelta
from pathlib import Path

import environ
from celery.schedules import crontab
from corsheaders.defaults import default_headers
from django.core.exceptions import ImproperlyConfigured

from utils.settings_validation import is_remote_host

BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env()
# `.env` holds development values. Production reads real environment variables only, so a
# development secret can never slip in. Elsewhere real variables win over .env (setdefault).
env_file = BASE_DIR / ".env"
if env_file.exists() and os.environ.get("DJANGO_SETTINGS_MODULE") != "config.settings.production":
    env.read_env(str(env_file))

IS_PRODUCTION = False  # config.settings.production sets it to True

# ---------------------------------------------------------------------------
# Core
# ---------------------------------------------------------------------------
SECRET_KEY = env("DJANGO_SECRET_KEY")
DEBUG = env.bool("DJANGO_DEBUG", default=False)
ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS", default=[])
CSRF_TRUSTED_ORIGINS = env.list("DJANGO_CSRF_TRUSTED_ORIGINS", default=[])

# Admin lives at a configurable path so it isn't trivially discoverable.
ADMIN_URL = env("DJANGO_ADMIN_URL", default="admin/")
if not ADMIN_URL.endswith("/"):
    raise ImproperlyConfigured("DJANGO_ADMIN_URL must end with a slash.")

DJANGO_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.postgres",  # pg_trgm trigram indexes for product search
]
THIRD_PARTY_APPS = [
    "rest_framework",
    "rest_framework_simplejwt",
    "rest_framework_simplejwt.token_blacklist",
    "django_filters",
    "corsheaders",
    "drf_spectacular",
]
LOCAL_APPS = [
    "apps.core",
    "apps.users",
    "apps.catalog",
    "apps.inventory",
    "apps.marketing",
    "apps.content",
    "apps.cart",
    "apps.orders",
    "apps.payments",
    "apps.reviews",
    "apps.dashboard",
    "apps.assistant",
]
INSTALLED_APPS = DJANGO_APPS + THIRD_PARTY_APPS + LOCAL_APPS

MIDDLEWARE = [
    "utils.middleware.RequestIDMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    # Compress JSON responses (product lists shrink ~80%): faster first response on mobile networks.
    "django.middleware.gzip.GZipMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

# ---------------------------------------------------------------------------
# Database (PostgreSQL)
# DATABASE_URL takes precedence (handy on PaaS providers); otherwise POSTGRES_* vars are used.
# ---------------------------------------------------------------------------
if env("DATABASE_URL", default=""):
    DATABASES = {"default": env.db("DATABASE_URL")}
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": env("POSTGRES_DB", default="app"),
            "USER": env("POSTGRES_USER", default="postgres"),
            "PASSWORD": env("POSTGRES_PASSWORD", default=""),
            "HOST": env("POSTGRES_HOST", default="localhost"),
            "PORT": env.int("POSTGRES_PORT", default=5432),
        }
    }
# Persistent connections: opening a TLS connection to a remote database (Neon) costs several
# round trips, so reuse it across requests.
DATABASES["default"]["CONN_MAX_AGE"] = env.int("DB_CONN_MAX_AGE", default=300)
DATABASES["default"]["CONN_HEALTH_CHECKS"] = True
# Neon's pooled endpoint (PgBouncer, transaction mode) cannot keep server-side cursors open
# between transactions.
DATABASES["default"]["DISABLE_SERVER_SIDE_CURSORS"] = True
# Over the internet, always encrypt. libpq's own default ("prefer") may silently fall back to
# plain text. `sslmode` in DATABASE_URL wins.
if is_remote_host(DATABASES["default"].get("HOST")):
    DATABASES["default"].setdefault("OPTIONS", {}).setdefault("sslmode", "require")
# Fail fast instead of hanging when the database is unreachable (seconds).
DATABASES["default"].setdefault("OPTIONS", {}).setdefault(
    "connect_timeout", env.int("DB_CONNECT_TIMEOUT", default=5)
)

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------
AUTH_USER_MODEL = "users.User"
AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
    # Django's /admin site for accounts with the Admin role (they are not superusers).
    "apps.users.backends.AdminRoleBackend",
]

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# Django's default PBKDF2 hasher list (Argon2 can be added by installing argon2-cffi).
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2SHA1PasswordHasher",
    "django.contrib.auth.hashers.ScryptPasswordHasher",
]

# Account / OTP behaviour
REQUIRE_EMAIL_VERIFICATION = env.bool("REQUIRE_EMAIL_VERIFICATION", default=True)
OTP_LENGTH = env.int("OTP_LENGTH", default=6)
OTP_EXPIRY_MINUTES = env.int("OTP_EXPIRY_MINUTES", default=10)
OTP_MAX_ATTEMPTS = env.int("OTP_MAX_ATTEMPTS", default=5)
STAFF_INVITE_EXPIRY_HOURS = env.int("STAFF_INVITE_EXPIRY_HOURS", default=48)
OTP_RESEND_COOLDOWN_SECONDS = env.int("OTP_RESEND_COOLDOWN_SECONDS", default=60)

# ---------------------------------------------------------------------------
# Internationalization
# ---------------------------------------------------------------------------
LANGUAGE_CODE = "en-us"
# Business days (reports, coupon expiry) are Bangladesh days. Timestamps are stored in UTC.
TIME_ZONE = env("DJANGO_TIME_ZONE", default="Asia/Dhaka")
USE_I18N = True
USE_TZ = True

# ---------------------------------------------------------------------------
# Static & media files
# ---------------------------------------------------------------------------
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}

# ---------------------------------------------------------------------------
# Django REST Framework
# ---------------------------------------------------------------------------
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ("apps.users.authentication.RoleAwareJWTAuthentication",),
    "DEFAULT_PERMISSION_CLASSES": ("rest_framework.permissions.IsAuthenticated",),
    # The frontend speaks camelCase (TypeScript); Python code stays snake_case.
    "DEFAULT_RENDERER_CLASSES": ("utils.camelcase.CamelCaseJSONRenderer",),
    "DEFAULT_PARSER_CLASSES": ("utils.camelcase.CamelCaseJSONParser",),
    "DEFAULT_PAGINATION_CLASS": "utils.pagination.StandardPagination",
    "PAGE_SIZE": env.int("API_PAGE_SIZE", default=12),
    "COERCE_DECIMAL_TO_STRING": False,
    "DEFAULT_FILTER_BACKENDS": (
        "django_filters.rest_framework.DjangoFilterBackend",
        "rest_framework.filters.SearchFilter",
        "rest_framework.filters.OrderingFilter",
    ),
    "DEFAULT_THROTTLE_CLASSES": (
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
        "rest_framework.throttling.ScopedRateThrottle",
    ),
    "DEFAULT_THROTTLE_RATES": {
        # A storefront page view makes several API calls; keep the global limits generous.
        "anon": env("THROTTLE_RATE_ANON", default="3000/hour"),
        "user": env("THROTTLE_RATE_USER", default="5000/hour"),
        # Sensitive authentication endpoints (see `throttle_scope` on the views).
        "auth_login": env("THROTTLE_RATE_AUTH_LOGIN", default="5/min"),
        "auth_register": env("THROTTLE_RATE_AUTH_REGISTER", default="10/hour"),
        "auth_otp": env("THROTTLE_RATE_AUTH_OTP", default="10/hour"),
        "auth_password": env("THROTTLE_RATE_AUTH_PASSWORD", default="10/hour"),
        # Public write endpoints that bots love.
        "checkout": env("THROTTLE_RATE_CHECKOUT", default="20/hour"),
        "order_track": env("THROTTLE_RATE_ORDER_TRACK", default="30/hour"),
        "newsletter": env("THROTTLE_RATE_NEWSLETTER", default="10/hour"),
        "contact": env("THROTTLE_RATE_CONTACT", default="5/hour"),
        "review": env("THROTTLE_RATE_REVIEW", default="10/hour"),
        "coupon": env("THROTTLE_RATE_COUPON", default="30/hour"),
        "upload": env("THROTTLE_RATE_UPLOAD", default="120/hour"),
        "assistant": env("THROTTLE_RATE_ASSISTANT", default="40/hour"),
    },
    "NUM_PROXIES": env.int("API_NUM_PROXIES", default=None),
    "EXCEPTION_HANDLER": "utils.exceptions.api_exception_handler",
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "TEST_REQUEST_DEFAULT_FORMAT": "json",
}

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=env.int("JWT_ACCESS_TOKEN_LIFETIME_MINUTES", default=15)),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=env.int("JWT_REFRESH_TOKEN_LIFETIME_DAYS", default=7)),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "UPDATE_LAST_LOGIN": True,
    "ALGORITHM": "HS256",
    # Falls back to SECRET_KEY when unset/empty; set a separate key to rotate JWTs independently.
    "SIGNING_KEY": env("JWT_SIGNING_KEY", default="") or SECRET_KEY,
    "AUTH_HEADER_TYPES": ("Bearer",),
    "USER_ID_FIELD": "id",
    "USER_ID_CLAIM": "user_id",
}

# ---------------------------------------------------------------------------
# OpenAPI / Swagger
# ---------------------------------------------------------------------------
API_DOCS_ENABLED = env.bool("API_DOCS_ENABLED", default=True)

SPECTACULAR_SETTINGS = {
    "TITLE": env("API_TITLE", default="ZenGadget API"),
    "DESCRIPTION": (
        "Backend for the ZenGadget gadget store (storefront + admin dashboard).\n\n"
        "* JSON keys are **camelCase**. Money is whole Bangladeshi Taka (BDT).\n"
        "* Authenticate with `Authorization: Bearer <access>` (click **Authorize**).\n"
        "* Guest carts send `X-Cart-Token: <cartToken>`.\n"
        '* Errors: `{"error": {"code", "message", "details"}}`.\n'
        "* Roles: customer < staff < manager < admin. Admin endpoints live under `/api/v1/admin/`."
    ),
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "COMPONENT_SPLIT_REQUEST": True,
    "SCHEMA_PATH_PREFIX": r"/api/(v[0-9]+/)?",
    "SWAGGER_UI_SETTINGS": {
        "persistAuthorization": True,
        "displayRequestDuration": True,
        "filter": True,
        "docExpansion": "none",
    },
    "POSTPROCESSING_HOOKS": [
        "drf_spectacular.hooks.postprocess_schema_enums",
        "utils.camelcase.camelize_schema",
    ],
    "ENUM_NAME_OVERRIDES": {
        "OrderStatusEnum": "apps.orders.models.OrderStatus",
        "PaymentMethodEnum": "apps.orders.models.PaymentMethod",
        "RoleEnum": "apps.users.models.Role",
        "StaffRoleEnum": "apps.users.serializers.STAFF_ROLES",
        "ProductStatusEnum": "apps.catalog.models.Product.Status",
        "CustomerStatusEnum": "apps.users.models.Customer.Status",
        "ReviewStatusEnum": "apps.reviews.models.Review.Status",
        "PaymentStatusEnum": "apps.payments.models.Payment.Status",
    },
    "TAGS": [
        {"name": "auth", "description": "Register, login, JWT refresh/logout, email OTP, passwords."},
        {"name": "account", "description": "The signed-in user's profile."},
        {
            "name": "storefront",
            "description": "Public catalogue, home page and store settings (Redis-cached).",
        },
        {"name": "cart", "description": "Guest and customer carts, coupons."},
        {"name": "wishlist", "description": "Saved products (signed-in customers)."},
        {"name": "checkout", "description": "Place orders, my orders, tracking."},
        {"name": "payments", "description": "SSLCommerz (bKash, Nagad, cards)."},
        {"name": "reviews", "description": "Product reviews."},
        {"name": "assistant", "description": "AI shopping assistant (streamed answers)."},
        {"name": "admin-catalog", "description": "Products, categories, brands, image uploads."},
        {"name": "admin-sales", "description": "Orders and customers."},
        {"name": "admin-inventory", "description": "Stock levels and history."},
        {"name": "admin-marketing", "description": "Coupons, discounts, flash sale, banners, subscribers."},
        {"name": "admin-content", "description": "Announcement, footer, home sections, store settings."},
        {"name": "admin-dashboard", "description": "KPIs, reports, CSV export, notifications, search."},
        {"name": "health", "description": "Liveness and readiness probes."},
    ],
}

# ---------------------------------------------------------------------------
# CORS
# ---------------------------------------------------------------------------
CORS_ALLOWED_ORIGINS = env.list("CORS_ALLOWED_ORIGINS", default=[])
CORS_ALLOW_ALL_ORIGINS = env.bool("CORS_ALLOW_ALL_ORIGINS", default=False)
CORS_ALLOW_CREDENTIALS = env.bool("CORS_ALLOW_CREDENTIALS", default=False)
CORS_EXPOSE_HEADERS = ["X-Request-ID", "X-Cart-Token", "X-Cache"]
CORS_ALLOW_HEADERS = [*default_headers, "x-cart-token", "idempotency-key"]

# ---------------------------------------------------------------------------
# Email
# EMAIL_URL examples: consolemail://, smtp+tls://user:pass@smtp.sendgrid.net:587
# Set EMAIL_BACKEND directly to use an API-based provider such as django-anymail.
# ---------------------------------------------------------------------------
_email_config = env.email_url("EMAIL_URL", default="consolemail://")
EMAIL_BACKEND = env("EMAIL_BACKEND", default=_email_config["EMAIL_BACKEND"])
EMAIL_HOST = _email_config.get("EMAIL_HOST", "localhost")
EMAIL_PORT = _email_config.get("EMAIL_PORT", 25)
EMAIL_HOST_USER = _email_config.get("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = _email_config.get("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = _email_config.get("EMAIL_USE_TLS", False)
EMAIL_USE_SSL = _email_config.get("EMAIL_USE_SSL", False)
EMAIL_TIMEOUT = env.int("EMAIL_TIMEOUT", default=10)
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="no-reply@example.com")
SERVER_EMAIL = DEFAULT_FROM_EMAIL

# ---------------------------------------------------------------------------
# Redis: cache (fast first responses), throttle counters, distributed locks.
# PostgreSQL stays the source of truth: nothing in Redis is needed to rebuild orders,
# payments or stock. Losing Redis only means slower responses until the cache warms up.
# ---------------------------------------------------------------------------
REDIS_URL = env("REDIS_URL", default="")

if REDIS_URL:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": REDIS_URL,
            "KEY_PREFIX": env("CACHE_KEY_PREFIX", default="zg"),
            "TIMEOUT": 300,
            "OPTIONS": {"socket_connect_timeout": 2, "socket_timeout": 2},
        }
    }
else:
    # Per-process cache: only for tests and quick local experiments without Docker.
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}

# Cache lifetimes (seconds). Writes also invalidate immediately via version bumps (utils/cache.py).
CACHE_TTL_CATALOG = env.int("CACHE_TTL_CATALOG", default=10 * 60)
CACHE_TTL_PRODUCT_LIST = env.int("CACHE_TTL_PRODUCT_LIST", default=5 * 60)
CACHE_TTL_HOME = env.int("CACHE_TTL_HOME", default=5 * 60)
CACHE_TTL_DASHBOARD = env.int("CACHE_TTL_DASHBOARD", default=60)

# ---------------------------------------------------------------------------
# Celery: background jobs (emails, payment reconciliation, cleanups, reports)
# ---------------------------------------------------------------------------
CELERY_ENABLED = env.bool("CELERY_ENABLED", default=False)
CELERY_BROKER_URL = env("CELERY_BROKER_URL", default="") or REDIS_URL
if CELERY_ENABLED and not CELERY_BROKER_URL:
    raise ImproperlyConfigured("CELERY_ENABLED=true requires REDIS_URL or CELERY_BROKER_URL.")

# Without a broker (tests), tasks execute synchronously in the calling process.
CELERY_TASK_ALWAYS_EAGER = not CELERY_ENABLED
CELERY_TASK_EAGER_PROPAGATES = False
CELERY_TASK_IGNORE_RESULT = True
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_TIMEZONE = TIME_ZONE
CELERY_TASK_TIME_LIMIT = 5 * 60
CELERY_TASK_SOFT_TIME_LIMIT = 4 * 60
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
# Acknowledge after the task finishes, so a crashed worker's task is redelivered. Tasks are
# therefore written to be idempotent (safe to run twice).
CELERY_TASK_ACKS_LATE = True
CELERY_TASK_REJECT_ON_WORKER_LOST = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
# Redis redelivers an unacknowledged task after this many seconds: keep it above the longest
# countdown/ETA we use, or delayed tasks would run twice.
CELERY_BROKER_TRANSPORT_OPTIONS = {"visibility_timeout": 2 * 60 * 60}
CELERY_TASK_DEFAULT_QUEUE = "default"
CELERY_TASK_ROUTES = {
    "apps.core.tasks.send_email": {"queue": "emails"},
    "apps.core.tasks.send_html_email": {"queue": "emails"},
}
CELERY_BEAT_SCHEDULE = {
    "purge-expired-otps": {
        "task": "apps.users.tasks.purge_expired_otps",
        "schedule": timedelta(hours=6),
    },
    "flush-expired-jwt": {
        "task": "apps.users.tasks.flush_expired_tokens",
        "schedule": crontab(hour=3, minute=10),
    },
    "cancel-unpaid-online-orders": {
        "task": "apps.orders.tasks.cancel_unpaid_online_orders",
        "schedule": timedelta(minutes=10),
    },
    "reconcile-pending-payments": {
        "task": "apps.payments.tasks.reconcile_pending_payments",
        "schedule": timedelta(minutes=15),
    },
    "sync-flash-sale": {
        "task": "apps.marketing.tasks.sync_flash_sale",
        "schedule": timedelta(minutes=1),
    },
    "deactivate-expired-coupons": {
        "task": "apps.marketing.tasks.deactivate_expired_coupons",
        "schedule": crontab(hour=0, minute=5),
    },
    "low-stock-digest": {
        "task": "apps.inventory.tasks.send_low_stock_digest",
        "schedule": crontab(hour=9, minute=0),
    },
    "abandoned-cart-reminders": {
        "task": "apps.cart.tasks.send_abandoned_cart_reminders",
        "schedule": crontab(minute=20),
    },
    "purge-stale-carts": {
        "task": "apps.cart.tasks.purge_stale_carts",
        "schedule": crontab(hour=4, minute=0),
    },
    "daily-sales-report": {
        "task": "apps.dashboard.tasks.send_daily_sales_report",
        "schedule": crontab(hour=8, minute=0),
    },
    "sync-knowledge": {
        "task": "apps.assistant.tasks.sync_knowledge",
        "schedule": timedelta(minutes=30),
    },
}

# ---------------------------------------------------------------------------
# ZenGadget business settings
# ---------------------------------------------------------------------------
FRONTEND_URL = env("FRONTEND_URL", default="http://localhost:3000").rstrip("/")
# Public URL of this API; SSLCommerz calls it back (IPN/success/fail). Must be reachable
# from the internet for real payments (use a tunnel such as ngrok in development).
BACKEND_URL = env("BACKEND_URL", default="http://localhost:8000").rstrip("/")
LOW_STOCK_THRESHOLD = env.int("LOW_STOCK_THRESHOLD", default=8)
PAYMENT_PENDING_EXPIRY_MINUTES = env.int("PAYMENT_PENDING_EXPIRY_MINUTES", default=30)
ABANDONED_CART_AFTER_HOURS = env.int("ABANDONED_CART_AFTER_HOURS", default=6)
GUEST_CART_RETENTION_DAYS = env.int("GUEST_CART_RETENTION_DAYS", default=30)
# Comma-separated staff addresses for low-stock alerts and the daily report (empty = all admins).
STORE_NOTIFY_EMAILS = env.list("STORE_NOTIFY_EMAILS", default=[])
MAX_UPLOAD_MB = env.int("MAX_UPLOAD_MB", default=8)

# ---------------------------------------------------------------------------
# Integrations
# ---------------------------------------------------------------------------
CLOUDINARY_CLOUD_NAME = env("CLOUDINARY_CLOUD_NAME", default="")
CLOUDINARY_API_KEY = env("CLOUDINARY_API_KEY", default="")
CLOUDINARY_API_SECRET = env("CLOUDINARY_API_SECRET", default="")
CLOUDINARY_FOLDER = env("CLOUDINARY_FOLDER", default="zengadget")

# SSLCommerz (bKash, Nagad, cards). Sandbox until SSLCOMMERZ_SANDBOX=false.
SSLCOMMERZ_STORE_ID = env("SSLCOMMERZ_STORE_ID", default="")
SSLCOMMERZ_STORE_PASSWORD = env("SSLCOMMERZ_STORE_PASSWORD", default="")
SSLCOMMERZ_SANDBOX = env.bool("SSLCOMMERZ_SANDBOX", default=True)
SSLCOMMERZ_TIMEOUT = env.int("SSLCOMMERZ_TIMEOUT", default=15)

# Shopping assistant (Gemini, plus Tavily for web search). No Gemini key = no chat on the site.
GEMINI_API_KEY = env("GEMINI_API_KEY", default="")
TAVILY_API_KEY = env("TAVILY_API_KEY", default="")
ASSISTANT_ENABLED = env.bool("ASSISTANT_ENABLED", default=True) and bool(GEMINI_API_KEY)
GEMINI_CHAT_MODEL = env("GEMINI_CHAT_MODEL", default="gemini-3.5-flash-lite")
GEMINI_FALLBACK_MODEL = env("GEMINI_FALLBACK_MODEL", default="gemini-3.1-flash-lite")
GEMINI_EMBEDDING_MODEL = env("GEMINI_EMBEDDING_MODEL", default="gemini-embedding-2")
ASSISTANT_DAILY_LIMIT = env.int("ASSISTANT_DAILY_LIMIT", default=1000)  # messages, all visitors together
ASSISTANT_MAX_PARALLEL = env.int("ASSISTANT_MAX_PARALLEL", default=2)  # chats at once per server process
ASSISTANT_MODEL_TIMEOUT = env.int("ASSISTANT_MODEL_TIMEOUT", default=12)  # seconds without an answer
ASSISTANT_TURN_TIMEOUT = env.int("ASSISTANT_TURN_TIMEOUT", default=45)  # seconds for a whole reply

# ---------------------------------------------------------------------------
# Logging
# LOG_FORMAT=json emits one JSON object per line (for log aggregators).
# ---------------------------------------------------------------------------
LOG_LEVEL = env("LOG_LEVEL", default="INFO").upper()
LOG_FORMAT = env("LOG_FORMAT", default="console")

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {
        "request_id": {"()": "utils.logging.RequestIDFilter"},
    },
    "formatters": {
        "console": {
            "format": "%(asctime)s %(levelname)s [%(name)s] [%(request_id)s] %(message)s",
        },
        "json": {
            "()": "pythonjsonlogger.json.JsonFormatter",
            "fmt": "%(asctime)s %(levelname)s %(name)s %(request_id)s %(message)s",
            "rename_fields": {"asctime": "timestamp", "levelname": "level", "name": "logger"},
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "json" if LOG_FORMAT == "json" else "console",
            "filters": ["request_id"],
        },
    },
    "root": {"handlers": ["console"], "level": LOG_LEVEL},
    "loggers": {
        "django": {"handlers": ["console"], "level": LOG_LEVEL, "propagate": False},
        # Avoid logging SQL (and with it, user data) unless explicitly requested.
        "django.db.backends": {"handlers": ["console"], "level": "WARNING", "propagate": False},
        "celery": {"handlers": ["console"], "level": LOG_LEVEL, "propagate": False},
    },
}
