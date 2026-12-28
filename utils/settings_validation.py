"""Validation of security-sensitive settings, run when production settings load."""

from collections.abc import Mapping
from typing import Any

MIN_SECRET_KEY_LENGTH = 50
MIN_SECRET_KEY_UNIQUE_CHARS = 5
INSECURE_EMAIL_BACKENDS = {
    "django.core.mail.backends.console.EmailBackend",
    "django.core.mail.backends.locmem.EmailBackend",
    "django.core.mail.backends.filebased.EmailBackend",
    "django.core.mail.backends.dummy.EmailBackend",
}


WEAK_SSL_MODES = {"disable", "allow", "prefer"}


def is_remote_host(host: str | None) -> bool:
    """Is the database reached over the internet? Docker services and private hosts have no dot."""
    host = host or ""
    return "." in host and not host.startswith(("/", "127.")) and host != "host.docker.internal"


def _is_weak_key(value: str) -> bool:
    return (
        len(value) < MIN_SECRET_KEY_LENGTH
        or len(set(value)) < MIN_SECRET_KEY_UNIQUE_CHARS
        or value.startswith("django-insecure")
        or "change-me" in value.lower()
    )


def validate_production_settings(settings: Mapping[str, Any]) -> list[str]:
    """Return a list of human-readable problems. Never echoes secret values."""
    errors: list[str] = []

    if settings.get("DEBUG"):
        errors.append("DJANGO_DEBUG must be false.")

    if _is_weak_key(settings.get("SECRET_KEY") or ""):
        errors.append(
            f"DJANGO_SECRET_KEY must be a random string of at least {MIN_SECRET_KEY_LENGTH} "
            "characters (not the example value)."
        )

    signing_key = (settings.get("SIMPLE_JWT") or {}).get("SIGNING_KEY") or ""
    if signing_key != settings.get("SECRET_KEY") and _is_weak_key(signing_key):
        errors.append("JWT_SIGNING_KEY is set but too weak; use a long random string.")

    allowed_hosts = settings.get("ALLOWED_HOSTS") or []
    if not allowed_hosts:
        errors.append("DJANGO_ALLOWED_HOSTS must list the hostnames this API serves.")
    elif "*" in allowed_hosts:
        errors.append("DJANGO_ALLOWED_HOSTS must not contain '*'.")

    if settings.get("CORS_ALLOW_ALL_ORIGINS"):
        errors.append("CORS_ALLOW_ALL_ORIGINS must be false; list CORS_ALLOWED_ORIGINS instead.")

    if settings.get("EMAIL_BACKEND") in INSECURE_EMAIL_BACKENDS:
        # Console/file backends would write one-time passwords into logs or disk.
        errors.append("EMAIL_URL / EMAIL_BACKEND must point to a real email provider.")

    # Customers are sent to FRONTEND_URL; SSLCommerz posts payment callbacks to BACKEND_URL.
    for name in ("FRONTEND_URL", "BACKEND_URL"):
        if not str(settings.get(name) or "").startswith("https://"):
            errors.append(f"{name} must be the public https:// address.")

    if settings.get("SSLCOMMERZ_SANDBOX") is False and not (
        settings.get("SSLCOMMERZ_STORE_ID") and settings.get("SSLCOMMERZ_STORE_PASSWORD")
    ):
        errors.append("SSLCOMMERZ_SANDBOX=false needs the live SSLCOMMERZ_STORE_ID and _PASSWORD.")

    return errors


def validate_production_database(database: Mapping[str, Any], *, url_is_set: bool) -> list[str]:
    """Production has exactly one way to choose its database, and never talks to it unencrypted."""
    if not url_is_set:
        return ["DATABASE_URL must be set to the production PostgreSQL (Neon) connection string."]
    if "postgresql" not in str(database.get("ENGINE")):
        return ["DATABASE_URL must be a postgresql:// address."]
    if (
        is_remote_host(database.get("HOST"))
        and (database.get("OPTIONS") or {}).get("sslmode") in WEAK_SSL_MODES
    ):
        return ["DATABASE_URL must use sslmode=require (or verify-full)."]
    return []
