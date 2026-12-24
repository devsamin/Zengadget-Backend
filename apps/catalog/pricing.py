"""
The single source of truth for "what does this product cost right now".

Port of the frontend's `priceFor()` (Frontend/lib/catalog.ts):

    price = min(
        sale price (or regular price),
        regular price - best active discount rule % (brand, category or parent category),
        live flash-sale price,
    )

It is computed INSIDE PostgreSQL as a queryset annotation, so the database can filter
(`minPrice`), sort (`price-asc`) and paginate on the real selling price without loading every
product into Python. PostgreSQL's LEAST() ignores NULLs, which is exactly the "no rule / no
flash deal" case.

Checkout uses the same annotation, so the price on the product page and the price charged
can never disagree.
"""

from decimal import ROUND_HALF_UP, Decimal

from django.db.models import (
    DecimalField,
    F,
    IntegerField,
    OuterRef,
    Q,
    QuerySet,
    Subquery,
    Value,
)
from django.db.models.functions import Cast, Coalesce, Least, Round
from django.utils import timezone


def with_pricing(queryset: QuerySet, now=None) -> QuerySet:
    """Annotate products with `price` and `flash_price` (whole Taka)."""
    from apps.marketing.models import DiscountRule, FlashSaleItem

    now = now or timezone.now()
    best_rule_percent = (
        DiscountRule.objects.filter(active=True)
        .filter(
            Q(scope=DiscountRule.Scope.BRAND, brand_id=OuterRef("brand_id"))
            | Q(scope=DiscountRule.Scope.CATEGORY, category_id=OuterRef("category_id"))
            | Q(scope=DiscountRule.Scope.CATEGORY, category_id=OuterRef("category__parent_id"))
        )
        .order_by("-percent")
        .values("percent")[:1]
    )
    live_flash_price = FlashSaleItem.objects.filter(
        product_id=OuterRef("pk"), flash_sale__active=True, flash_sale__ends_at__gt=now
    ).values("price")[:1]

    # round(regular * (100 - pct) / 100): cast to numeric first, otherwise PostgreSQL does
    # integer division and silently drops the fraction. ROUND(numeric) rounds half away from
    # zero, same as JavaScript's Math.round for positive prices.
    rule_price = Cast(
        Round(
            Cast(
                F("regular_price") * (Value(100) - Subquery(best_rule_percent)),
                DecimalField(max_digits=16, decimal_places=2),
            )
            / Value(Decimal(100))
        ),
        IntegerField(),
    )
    return queryset.annotate(
        flash_price=Subquery(live_flash_price, output_field=IntegerField()),
        price=Least(
            Coalesce(F("sale_price"), F("regular_price")),
            rule_price,
            F("flash_price"),
            output_field=IntegerField(),
        ),
    )


def round_half_up(value) -> int:
    """Round like JavaScript's Math.round (Python's round() uses banker's rounding: 2.5 -> 2)."""
    return int(Decimal(str(value)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def display_prices(product) -> dict:
    """compareAt / discountPercent / inFlashSale for an annotated product (frontend ProductView)."""
    price = product.price
    compare_at = product.regular_price if price < product.regular_price else None
    discount = round_half_up((1 - Decimal(price) / Decimal(compare_at)) * 100) if compare_at else 0
    return {
        "price": price,
        "compare_at": compare_at,
        "discount_percent": discount,
        "in_flash_sale": product.flash_price is not None,
    }
