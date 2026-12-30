"""
What the assistant can look up. Every tool only reads: the assistant cannot place, change or
cancel anything, whatever a customer (or a web page) tells it to do.
"""

from typing import Literal

import requests
from django.conf import settings
from django.db.models import Count
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool

from apps.catalog import selectors as catalog
from apps.orders.models import Order

from . import knowledge

MAX_PRODUCTS = 6


@tool
def search_products(
    query: str = "",
    category: str = "",
    brand: str = "",
    min_price: int | None = None,
    max_price: int | None = None,
    in_stock_only: bool = False,
    on_sale_only: bool = False,
    sort: Literal["best_match", "popular", "newest", "price-asc", "price-desc", "rating"] = "best_match",
) -> str:
    """Search the store's catalogue. Returns today's prices and stock.

    Args:
        query: What the customer wants, in English, e.g. "wireless earbuds". Leave empty to browse.
        category: A category slug from the store facts.
        brand: Brand name, e.g. "Sony".
        min_price: Lowest price in Taka.
        max_price: Highest price in Taka.
        in_stock_only: Hide products that are out of stock.
        on_sale_only: Only discounted products.
        sort: Order of the results. Use price-asc for "cheapest".
    """
    products = catalog.filter_products(
        {
            "category": category,
            "minPrice": str(min_price or ""),
            "maxPrice": str(max_price or ""),
            "inStock": str(in_stock_only),
            "onSale": str(on_sale_only),
            "sort": "popular" if sort == "best_match" else sort,
        }
    )
    if brand:
        products = products.filter(brand__name__icontains=brand.strip())
    if query.strip():
        # Exact words first, then products that mean the same ("earphones" finds earbuds).
        found = list(catalog.search_products(products, query)[:MAX_PRODUCTS])
        if len(found) < MAX_PRODUCTS:
            seen = {p.pk for p in found}
            similar = knowledge.nearest_products(query, products, MAX_PRODUCTS)
            found = (found + [p for p in similar if p.pk not in seen])[:MAX_PRODUCTS]
        if sort in ("price-asc", "price-desc"):
            found.sort(key=lambda p: p.price, reverse=sort == "price-desc")
    else:
        found = list(products[:MAX_PRODUCTS])
    if not found:
        return "No matching products. Try fewer filters, or tell the customer we do not have it."
    return "\n".join(f"- {knowledge.describe(p)} | {p.short_description}" for p in found)


@tool
def my_orders(config: RunnableConfig) -> str:
    """The signed-in customer's latest orders: number, status, items, total and payment."""
    user_id = config["configurable"].get("user_id")
    if user_id is None:
        return (
            "The customer is not signed in, so their orders are not visible here. They can sign in at "
            "/login, or open /track-order with the order number and the phone number used at checkout."
        )
    orders = (
        Order.objects.filter(customer__user_id=user_id)
        .annotate(item_count=Count("items"))
        .prefetch_related("items")
        .order_by("-created_at")[:5]
    )
    lines = [
        f"- {o.number} | link: /account/orders/{o.number} | placed {o.created_at:%d %b %Y} | "
        f"status: {o.status} | total ৳{o.total:,} | {o.get_payment_method_display()}, "
        f"{'paid' if o.paid else 'not paid yet'} | items: {', '.join(map(str, o.items.all()))}"
        for o in orders
    ]
    return "\n".join(lines) or "This customer has no orders yet."


@tool(response_format="content_and_artifact")
def web_search(query: str) -> tuple[str, list[dict]]:
    """Search the web for general gadget knowledge the store data does not have, such as
    compatibility or how a technology works. Never for this store's prices, stock or policies.

    Args:
        query: A short search query in English.
    """
    response = requests.post(
        "https://api.tavily.com/search",
        headers={"Authorization": f"Bearer {settings.TAVILY_API_KEY}"},
        json={"query": query[:300], "max_results": 3},
        timeout=10,
    )
    response.raise_for_status()
    results = [r for r in response.json()["results"] if r["url"].startswith("https://")]
    text = "\n\n".join(f"{r['title']} ({r['url']})\n{r['content'][:700]}" for r in results)
    return text or "Nothing useful found.", [{"title": r["title"], "url": r["url"]} for r in results]


def available_tools() -> list:
    return [search_products, my_orders, *([web_search] if settings.TAVILY_API_KEY else [])]
