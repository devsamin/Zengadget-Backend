"""
The knowledge base behind the assistant (the "R" in RAG): what is indexed, how it stays up to
date, and how the pieces that match a question are found.
"""

import hashlib
import logging
from dataclasses import dataclass

from django.conf import settings
from pgvector.django import CosineDistance

from apps.catalog.models import Product
from apps.catalog.pricing import display_prices
from apps.catalog.selectors import base_products
from apps.content.models import StoreSettings

from . import embeddings
from .faq import FAQ
from .models import KnowledgeChunk

logger = logging.getLogger(__name__)

CHUNK_SIZE = 1500  # characters
# Cosine distance, measured on this store: good matches 0.20-0.37, off-topic questions from 0.38.
MAX_DISTANCE = 0.38


@dataclass(frozen=True)
class Document:
    key: str
    title: str
    text: str
    url: str = ""
    product_id: int | None = None

    @property
    def content_hash(self) -> str:
        source = "\n".join([settings.GEMINI_EMBEDDING_MODEL, self.title, self.url, self.text])
        return hashlib.sha1(source.encode(), usedforsecurity=False).hexdigest()


@dataclass(frozen=True)
class Passage:
    title: str
    text: str
    url: str


# ---------------------------------------------------------------------------
# Building and updating the index
# ---------------------------------------------------------------------------
def _split(text: str) -> list[str]:
    """Long texts become several chunks, cut between paragraphs."""
    chunks = [""]
    for paragraph in filter(None, (p.strip() for p in text.split("\n\n"))):
        if chunks[-1] and len(chunks[-1]) + len(paragraph) > CHUNK_SIZE:
            chunks.append("")
        chunks[-1] = f"{chunks[-1]}\n\n{paragraph}".strip()
    return [chunk for chunk in chunks if chunk]


def _product_text(product: Product) -> str:
    specs = "; ".join(f"{s.get('label')}: {s.get('value')}" for s in product.specifications)
    variants = ", ".join(v.name for v in product.variants.all())
    parts = [
        f"{product.name}. Brand: {product.brand.name}. Category: {product.category.name}.",
        product.short_description,
        product.description,
        f"Features: {'; '.join(map(str, product.features))}." if product.features else "",
        f"Specifications: {specs}." if specs else "",
        f"{product.variant_label or 'Options'}: {variants}." if variants else "",
        f"Warranty: {product.warranty}." if product.warranty else "",
    ]
    return "\n".join(filter(None, parts))


def build_documents() -> list[Document]:
    store = StoreSettings.load()
    documents = [
        Document(f"product:{p.pk}", p.name, _product_text(p), f"/products/{p.slug}", p.pk)
        for p in base_products()
    ]
    for key, title, text, url in (
        ("returns", "Return policy", store.return_policy, "/returns"),
        ("refunds", "Refund policy", store.refund_policy, "/returns"),
        ("privacy", "Privacy policy", store.privacy_policy, "/privacy"),
        ("terms", "Terms and conditions", store.terms, "/terms"),
    ):
        documents += [Document(f"{key}:{i}", title, part, url) for i, part in enumerate(_split(text))]
    documents += [Document(f"faq:{i}", q, a, "/faq") for i, (q, a) in enumerate(FAQ)]
    return documents


def sync() -> dict[str, int]:
    """Bring the index in line with the store. Costs nothing when nothing changed."""
    documents = {d.key: d for d in build_documents()}
    known = dict(KnowledgeChunk.objects.values_list("key", "content_hash"))
    changed = [d for d in documents.values() if known.get(d.key) != d.content_hash]
    if changed:
        vectors = embeddings.embed_documents([(d.title, d.text) for d in changed])
        KnowledgeChunk.objects.bulk_create(
            [
                KnowledgeChunk(
                    key=d.key,
                    title=d.title,
                    url=d.url,
                    text=d.text,
                    product_id=d.product_id,
                    content_hash=d.content_hash,
                    embedding=vector,
                )
                for d, vector in zip(changed, vectors, strict=True)
            ],
            update_conflicts=True,
            unique_fields=["key"],
            update_fields=["title", "url", "text", "product", "content_hash", "embedding", "updated_at"],
        )
    removed, _ = KnowledgeChunk.objects.exclude(key__in=documents).delete()
    return {"total": len(documents), "updated": len(changed), "removed": removed}


# ---------------------------------------------------------------------------
# Searching
# ---------------------------------------------------------------------------
def describe(product: Product) -> str:
    """One line with today's price and stock. `product` comes from `base_products()`."""
    prices = display_prices(product)
    price = f"৳{prices['price']:,}"
    if prices["compare_at"]:
        price += f" (was ৳{prices['compare_at']:,}, {prices['discount_percent']}% off)"
    options = "; ".join(
        f"{v.name}{f' {v.price_delta:+,}' if v.price_delta else ''}{'' if v.stock else ' (out of stock)'}"
        for v in product.variants.all()
    )
    parts = [
        f"{product.name} | link: /products/{product.slug}",
        f"price: {price}",
        "in stock" if product.stock else "OUT OF STOCK",
        f"rating: {product.rating:.1f}/5 ({product.review_count} reviews)" if product.review_count else "",
        f"{product.variant_label or 'options'}: {options}" if options else "",
    ]
    return " | ".join(filter(None, parts))


def nearest_products(question: str, products, limit: int) -> list[Product]:
    """The products in the `products` queryset closest in meaning to the question."""
    distance = CosineDistance("embedding", embeddings.embed_question(question))
    ids = list(
        KnowledgeChunk.objects.filter(product__in=products.values("pk"))
        .annotate(distance=distance)
        .filter(distance__lt=MAX_DISTANCE)
        .order_by("distance")
        .values_list("product_id", flat=True)[:limit]
    )
    found = {p.pk: p for p in products.filter(pk__in=ids)}
    return [found[pk] for pk in ids if pk in found]


def search(question: str, limit: int = 6) -> list[Passage]:
    chunks = list(
        KnowledgeChunk.objects.annotate(
            distance=CosineDistance("embedding", embeddings.embed_question(question))
        )
        .filter(distance__lt=MAX_DISTANCE)
        .order_by("distance")
        .defer("embedding")[:limit]
    )
    # Hidden, archived or deleted products disappear here even before the next sync.
    products = {
        p.pk: p for p in base_products().filter(pk__in=[c.product_id for c in chunks if c.product_id])
    }
    passages = []
    for chunk in chunks:
        if chunk.product_id is None:
            passages.append(Passage(chunk.title, chunk.text, chunk.url))
        elif product := products.get(chunk.product_id):
            passages.append(Passage(chunk.title, f"{describe(product)}\n{chunk.text}", chunk.url))
    return passages
