"""
Sales analytics (port of Frontend/lib/analytics.ts), computed with SQL aggregation instead of
loading every order into memory.

Revenue rule (same as the frontend): Cancelled and Returned orders count as orders but never
as revenue, units or profit.
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from django.db.models import Count, ExpressionWrapper, F, IntegerField, Max, Q, Sum
from django.db.models.functions import Coalesce, TruncDate
from django.utils import timezone

from apps.catalog.models import Category
from apps.orders.models import RELEASED_STATUSES, Order, OrderItem, OrderStatus

REVENUE = ~Q(status__in=RELEASED_STATUSES)
ITEM_REVENUE = ~Q(order__status__in=RELEASED_STATUSES)


@dataclass(frozen=True)
class Range:
    start: date  # inclusive, Dhaka calendar days
    end: date

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    @property
    def start_at(self) -> datetime:
        return timezone.make_aware(datetime.combine(self.start, time.min))

    @property
    def end_at(self) -> datetime:
        return timezone.make_aware(datetime.combine(self.end, time.max))

    def previous(self) -> "Range":
        return Range(self.start - timedelta(days=self.days), self.start - timedelta(days=1))


def last_days(days: int) -> Range:
    today = timezone.localdate()
    return Range(today - timedelta(days=days - 1), today)


def orders_in(r: Range):
    return Order.objects.filter(created_at__gte=r.start_at, created_at__lte=r.end_at)


def items_in(r: Range):
    return OrderItem.objects.filter(order__created_at__gte=r.start_at, order__created_at__lte=r.end_at)


def summarise(r: Range) -> dict:
    o = orders_in(r).aggregate(
        orders=Count("id"),
        paying=Count("id", filter=REVENUE),
        revenue=Coalesce(Sum("total", filter=REVENUE), 0),
        goods=Coalesce(Sum(F("subtotal") - F("discount"), filter=REVENUE), 0),
    )
    i = items_in(r).aggregate(
        units=Coalesce(Sum("qty", filter=ITEM_REVENUE), 0),
        cost=Coalesce(Sum(F("cost") * F("qty"), filter=ITEM_REVENUE), 0),
    )
    return {
        "revenue": o["revenue"],
        "orders": o["orders"],
        "units": i["units"],
        "average": round(o["revenue"] / o["paying"]) if o["paying"] else 0,
        "profit": o["goods"] - i["cost"],
    }


def trend(current: float, previous: float) -> float | None:
    """Percentage change vs the previous period of equal length (None when there is no base)."""
    if not previous:
        return None
    return round((current - previous) / previous * 100, 1)


def series(r: Range) -> list[dict]:
    """Revenue and orders per day (<=31 days), per week (<=120) or per month, like the frontend chart."""
    tz = timezone.get_default_timezone()
    rows = (
        orders_in(r)
        .annotate(day=TruncDate("created_at", tzinfo=tz))
        .values("day")
        .annotate(orders=Count("id"), revenue=Coalesce(Sum("total", filter=REVENUE), 0))
    )
    per_day = {row["day"]: row for row in rows}
    step = 1 if r.days <= 31 else 7 if r.days <= 120 else 30
    buckets = -(-r.days // step)  # ceil
    points = []
    for index in range(buckets):
        bucket_end = r.end - timedelta(days=(buckets - 1 - index) * step)
        bucket_start = max(r.start, bucket_end - timedelta(days=step - 1))
        point = {"label": _label(bucket_end, step), "date": bucket_end.isoformat(), "revenue": 0, "orders": 0}
        day = bucket_start
        while day <= bucket_end:
            if day in per_day:
                point["revenue"] += per_day[day]["revenue"]
                point["orders"] += per_day[day]["orders"]
            day += timedelta(days=1)
        points.append(point)
    return points


def _label(day: date, step: int) -> str:
    return day.strftime("%b") if step >= 30 else f"{day.day} {day.strftime('%b')}"


def status_breakdown(r: Range) -> list[dict]:
    counts = dict(orders_in(r).values_list("status").annotate(n=Count("id")))
    return [{"label": s, "value": counts.get(s, 0)} for s in OrderStatus.values]


def payment_breakdown(r: Range) -> list[dict]:
    rows = (
        orders_in(r)
        .filter(REVENUE)
        .values("payment_method")
        .annotate(orders=Count("id"), revenue=Coalesce(Sum("total"), 0))
        .order_by("-revenue")
    )
    return [
        {"method": row["payment_method"], "orders": row["orders"], "revenue": row["revenue"]} for row in rows
    ]


def product_performance(r: Range, limit: int | None = 20) -> list[dict]:
    line_revenue = ExpressionWrapper(F("price") * F("qty"), output_field=IntegerField())
    line_profit = ExpressionWrapper((F("price") - F("cost")) * F("qty"), output_field=IntegerField())
    rows = (
        items_in(r)
        .filter(ITEM_REVENUE)
        .values("product_id")
        .annotate(
            name=Max("name"),
            image=Max("image"),
            units=Sum("qty"),
            revenue=Sum(line_revenue),
            profit=Sum(line_profit),
        )
        .order_by("-units", "-revenue")
    )
    rows = rows[:limit] if limit else rows
    return [
        {"id": row["product_id"], **{k: row[k] for k in ("name", "image", "units", "revenue", "profit")}}
        for row in rows
    ]


def category_revenue(r: Range) -> list[dict]:
    """Revenue per top-level category (sub-category sales roll up into their parent)."""
    categories = {c["id"]: c for c in Category.objects.values("id", "name", "parent_id")}
    rows = (
        items_in(r)
        .filter(ITEM_REVENUE)
        .values("product__category_id")
        .annotate(revenue=Sum(ExpressionWrapper(F("price") * F("qty"), output_field=IntegerField())))
    )
    totals: dict[str, int] = {}
    for row in rows:
        category = categories.get(row["product__category_id"])
        root = categories.get(category["parent_id"]) if category and category["parent_id"] else category
        name = root["name"] if root else "Other"
        totals[name] = totals.get(name, 0) + (row["revenue"] or 0)
    return sorted(({"label": k, "value": v} for k, v in totals.items()), key=lambda x: -x["value"])


def top_customers(r: Range, limit: int = 10) -> list[dict]:
    rows = (
        orders_in(r)
        .values("customer_id", "customer__name", "customer__phone")
        .annotate(orders=Count("id"), spent=Coalesce(Sum("total", filter=REVENUE), 0), last=Max("created_at"))
        .order_by("-spent")[:limit]
    )
    return [
        {
            "id": str(row["customer_id"]),
            "name": row["customer__name"],
            "phone": row["customer__phone"],
            "orders": row["orders"],
            "spent": row["spent"],
            "last_order_at": row["last"],
        }
        for row in rows
    ]
