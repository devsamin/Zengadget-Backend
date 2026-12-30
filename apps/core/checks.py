"""
Extra `python manage.py check --deploy` warnings: settings that let the site start in production
but leave something switched off or weaker than intended. Nothing here prints a secret value.
"""

from urllib.parse import urlsplit

from django.conf import settings
from django.core.checks import Info, Warning, register

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "0.0.0.0"}  # noqa: S104


@register(deploy=True)
def production_services(app_configs, **kwargs):
    if not settings.IS_PRODUCTION:
        return []
    found = []

    def warn(number: int, message: str, hint: str, level=Warning) -> None:
        found.append(level(message, hint=hint, id=f"zengadget.W{number:03}"))

    if not settings.REDIS_URL:
        warn(1, "REDIS_URL is not set.", "Rate limits and checkout locks then differ per process.")
    if not settings.CELERY_ENABLED:
        warn(2, "CELERY_ENABLED is not true.", "Scheduled jobs do not run and emails slow down requests.")
    if settings.REST_FRAMEWORK["NUM_PROXIES"] is None:
        warn(
            3,
            "API_NUM_PROXIES is not set.",
            "A faked X-Forwarded-For header gets around login limits. See 'Client addresses' in README.md.",
        )
    if not (
        settings.CLOUDINARY_CLOUD_NAME and settings.CLOUDINARY_API_KEY and settings.CLOUDINARY_API_SECRET
    ):
        warn(4, "Cloudinary is not configured.", "Image uploads in the admin will fail.")
    if settings.FRONTEND_URL not in settings.CORS_ALLOWED_ORIGINS:
        warn(5, "CORS_ALLOWED_ORIGINS does not contain FRONTEND_URL.", "Browsers will block the storefront.")
    if any(urlsplit(origin).hostname in _LOCAL_HOSTS for origin in settings.CORS_ALLOWED_ORIGINS):
        warn(6, "CORS_ALLOWED_ORIGINS contains a local address.", "List only the public storefront.")
    if settings.DEFAULT_FROM_EMAIL.rstrip(">").endswith("@example.com"):
        warn(7, "DEFAULT_FROM_EMAIL is the example address.", "Customer emails will be rejected as spam.")
    if not (settings.SSLCOMMERZ_STORE_ID and settings.SSLCOMMERZ_STORE_PASSWORD):
        warn(8, "SSLCommerz is not configured.", "bKash, Nagad and card payments cannot start.")
    elif settings.SSLCOMMERZ_SANDBOX:
        warn(9, "SSLCommerz is in sandbox mode.", "No real money is charged until it is switched off.", Info)
    if not settings.ASSISTANT_ENABLED:
        warn(10, "The shopping assistant is off.", "Set GEMINI_API_KEY to show the chat button.", Info)
    elif not settings.TAVILY_API_KEY:
        warn(11, "TAVILY_API_KEY is not set.", "The assistant then answers without web search.", Info)
    return found
