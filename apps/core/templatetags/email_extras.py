"""Template filters for the emails."""

from django import template
from django.conf import settings

register = template.Library()


@register.filter
def taka(amount) -> str:
    """1850 -> ৳1,850"""
    return f"৳{int(amount or 0):,}"


@register.filter
def times(price, qty) -> int:
    return price * qty


@register.filter
def public_image(url: str) -> str:
    """
    An address a mail app can load, or "" when there is none. Demo images are paths on the
    storefront, which mail apps can only reach once FRONTEND_URL is a public https address.
    """
    url = f"{settings.FRONTEND_URL}{url}" if (url or "").startswith("/") else (url or "")
    return url if url.startswith("https://") else ""
