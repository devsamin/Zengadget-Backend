"""
Runs one chat turn and yields what the browser should show, as (event, data) pairs:

    status  {"step": "search_products"}   the assistant is looking something up; text so far is void
    delta   {"text": "..."}               the next piece of the answer
    done    {"text", "products", "sources"}  the complete, checked answer
    error   {"code", "message"}

Conversations live in Redis for a few hours, never in the database.
"""

import logging
import re
import threading
import time
from collections.abc import Iterator
from uuid import UUID

from django.conf import settings
from django.core.cache import cache
from django.db.models import F, Q, TextField, Value
from django.utils import timezone

from apps.catalog.selectors import base_products, card_products
from apps.catalog.serializers import ProductCardSerializer

logger = logging.getLogger(__name__)

HISTORY_MESSAGES = 10
HISTORY_TTL = 6 * 60 * 60
MAX_CARDS = 3

# A chat holds a server thread for several seconds. Never let chats take them all: the rest of
# the shop has to stay fast.
_slots = threading.BoundedSemaphore(settings.ASSISTANT_MAX_PARALLEL)

_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_PRODUCT_URL = re.compile(r"^/products/([-\w]+)/?$")

BUSY = ("busy", "Many customers are chatting right now. Please try again in a moment.")
RESTING = ("daily_limit", "The assistant is resting for today. Please contact us by phone or WhatsApp.")
FAILED = ("failed", "I could not answer just now. Please try again, or contact us on WhatsApp.")


def _history_key(user_id, conversation_id: UUID) -> str:
    # The owner is part of the key: after signing out, nobody can continue the conversation.
    return f"assistant:{user_id or 'guest'}:{conversation_id}"


def _within_daily_limit() -> bool:
    """A ceiling on the Gemini bill, whatever happens to the per-visitor rate limit."""
    key = f"assistant:used:{timezone.localdate():%Y%m%d}"
    cache.add(key, 0, timeout=2 * 24 * 60 * 60)
    return cache.incr(key) <= settings.ASSISTANT_DAILY_LIMIT


def _check_links(text: str, sources: list[dict]) -> tuple[str, list]:
    """
    Keep links to our own pages and to pages that were really searched, and return the linked
    products. Models sometimes mistype a product's address or only name the product: both become
    the right link.
    """
    slugs = [m[1] for _, url in _LINK.findall(text) if (m := _PRODUCT_URL.match(url))]
    found = (
        card_products(base_products())
        .annotate(answer=Value(text, output_field=TextField()))
        .filter(Q(slug__in=slugs) | Q(answer__icontains=F("name")))
    )
    products = {p.slug: p for p in found}
    by_name = {p.name.casefold(): p for p in products.values()}
    allowed = {s["url"] for s in sources}

    def check(match: re.Match) -> str:
        label, url = match.groups()
        if product := _PRODUCT_URL.match(url):
            if product[1] in products:
                return match[0]
            named = by_name.get(label.casefold())
            return f"[{label}](/products/{named.slug})" if named else label
        internal = url.startswith("/") and not url.startswith("//")
        return match[0] if internal or url in allowed else label

    text = _LINK.sub(check, text)

    # Longest name first, so "Watch 5 Pro" is not linked as "Watch 5". A one-word name could be an
    # ordinary word.
    for product in sorted(products.values(), key=lambda p: -len(p.name)):
        if " " in product.name and f"(/products/{product.slug})" not in text:
            text = _link_first_mention(text, product)

    linked = [m[1] for _, url in _LINK.findall(text) if (m := _PRODUCT_URL.match(url))]
    return text, [products[slug] for slug in dict.fromkeys(linked) if slug in products][:MAX_CARDS]


def _link_first_mention(text: str, product) -> str:
    name = re.compile(rf"(?<!\w)\*{{0,2}}({re.escape(product.name)})\*{{0,2}}(?!\w)", re.IGNORECASE)
    position = 0
    # Look only between the links that are already there.
    for start, end in [*(m.span() for m in _LINK.finditer(text)), (len(text), len(text))]:
        if match := name.search(text, position, start):
            return f"{text[: match.start()]}[{match[1]}](/products/{product.slug}){text[match.end() :]}"
        position = end
    return text


def reply(*, user_id, conversation_id: UUID, message: str) -> Iterator[tuple[str, dict]]:
    def error(problem: tuple[str, str]) -> tuple[str, dict]:
        return "error", {"code": problem[0], "message": problem[1]}

    if not _slots.acquire(blocking=False):
        yield error(BUSY)
        return
    try:
        if not _within_daily_limit():
            yield error(RESTING)
            return
        yield from _run(user_id, conversation_id, message)
    except Exception:
        logger.exception("Assistant: reply failed")
        yield error(FAILED)
    finally:
        _slots.release()


def _run(user_id, conversation_id: UUID, message: str) -> Iterator[tuple[str, dict]]:
    yield "status", {"step": "thinking"}
    from .graph import assistant_graph  # heavy: see the module

    key = _history_key(user_id, conversation_id)
    history = [*cache.get(key, []), ["human", message]][-HISTORY_MESSAGES:]
    deadline = time.monotonic() + settings.ASSISTANT_TURN_TIMEOUT
    text, sources = "", []

    for mode, chunk in assistant_graph().stream(
        {"messages": [tuple(m) for m in history]},
        {"configurable": {"user_id": user_id}},
        stream_mode=["custom", "messages", "updates"],
    ):
        if time.monotonic() > deadline:
            raise TimeoutError("The assistant took too long.")
        if mode == "custom":
            yield "status", {"step": chunk}
        elif mode == "messages":
            piece, about = chunk
            if about["langgraph_node"] == "agent" and piece.type == "AIMessageChunk" and piece.text:
                yield "delta", {"text": piece.text}
        elif "agent" in chunk:
            text = chunk["agent"]["messages"][-1].text  # the last one is the answer
        elif "tools" in chunk:
            for result in chunk["tools"]["messages"]:
                sources += result.artifact or []

    if not text.strip():
        raise ValueError("The model returned an empty answer.")
    text, products = _check_links(text.strip(), sources)
    cache.set(key, [*history, ["ai", text]][-HISTORY_MESSAGES:], timeout=HISTORY_TTL)
    # Only the pages the answer refers to are worth showing.
    cited = [s for s in sources if s["url"] in text] or sources[:3]
    yield (
        "done",
        {"text": text, "products": ProductCardSerializer(products, many=True).data, "sources": cited},
    )
