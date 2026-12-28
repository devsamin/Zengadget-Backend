"""Template filters for the emails."""

import re
import unicodedata

from django import template
from django.conf import settings

from utils.money import taka as format_taka

register = template.Library()


@register.filter
def taka(amount) -> str:
    """150000 -> ৳1,50,000"""
    return format_taka(amount or 0)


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


# Anyone can type any name and address together with somebody else's email address. Without these
# two filters our own branded email could carry a stranger's link: mail apps turn even a plain
# "evil.com" into one. A space after the dot stops that.
LINK_RE = re.compile(r"\S*://\S*|www\.\S*|\S+@\S+", re.IGNORECASE)
DOT_BEFORE_LETTER_RE = re.compile(r"[.\u3002\uff0e\uff61](?=[^\W\d_])")
NAME_MAX_LENGTH = 60


@register.filter
def person_name(value) -> str:
    """A typed name as letters only (any script); "" when it contains a link or email address."""
    value = value or ""
    if LINK_RE.search(value):
        return ""
    # L = letters, M = vowel signs (Bangla); the last two are invisible joiners Bangla needs.
    kept = "".join(c if unicodedata.category(c)[0] in "LM" or c in ".'’-\u200c\u200d" else " " for c in value)
    return " ".join(DOT_BEFORE_LETTER_RE.sub(". ", kept).split())[:NAME_MAX_LENGTH].strip()


@register.filter
def without_links(value) -> str:
    """Typed text (an address) on one line, without anything a mail app would make clickable."""
    return " ".join(DOT_BEFORE_LETTER_RE.sub(". ", LINK_RE.sub(" ", value or "")).split())
