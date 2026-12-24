from datetime import datetime

from django.conf import settings
from django.db.models import Count, Q
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema, inline_serializer
from rest_framework import serializers
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.catalog.models import Product
from apps.core.models import Activity
from apps.orders.models import Order, OrderStatus
from apps.orders.serializers import OrderSummarySerializer
from apps.users.models import Customer
from utils import cache as zcache
from utils.csv_export import csv_response
from utils.permissions import IsManagerRole, IsStaffRole

from . import analytics as a

ANY = serializers.JSONField()


def _summary_with_trends(r: a.Range) -> dict:
    current, previous = a.summarise(r), a.summarise(r.previous())
    return {
        "current": current,
        "previous": previous,
        "trends": {key: a.trend(current[key], previous[key]) for key in current},
    }


def _build_dashboard(days: int) -> dict:
    r = a.last_days(days)
    recent = (
        Order.objects.annotate(item_count=Count("items"))
        .prefetch_related("items")
        .order_by("-created_at")[:8]
    )
    low_stock = list(
        Product.objects.filter(stock__lte=settings.LOW_STOCK_THRESHOLD, status=Product.Status.ACTIVE)
        .order_by("stock", "name")
        .values("id", "name", "sku", "stock", "images")[:8]
    )
    for product in low_stock:
        product["image"] = (product.pop("images") or [""])[0]
    counts = {
        "products": Product.objects.count(),
        "customers": Customer.objects.count(),
        "pending_orders": Order.objects.filter(status=OrderStatus.PENDING).count(),
        "low_stock": Product.objects.filter(
            stock__lte=settings.LOW_STOCK_THRESHOLD, status=Product.Status.ACTIVE
        ).count(),
    }
    return {
        "range": {"from": r.start, "to": r.end, "days": r.days},
        "summary": _summary_with_trends(r),
        "series": a.series(r),
        "status_breakdown": a.status_breakdown(r),
        "best_sellers": a.product_performance(r, limit=5),
        "recent_orders": OrderSummarySerializer(recent, many=True).data,
        "low_stock": low_stock,
        "counts": counts,
    }


@extend_schema(
    tags=["admin-dashboard"],
    parameters=[OpenApiParameter("days", int, enum=[7, 30, 90, 365], description="Default 30.")],
    responses=inline_serializer(name="Dashboard", fields={"summary": ANY, "series": ANY, "counts": ANY}),
)
class DashboardView(APIView):
    """KPIs vs the previous period, revenue chart, order statuses, best sellers, recent orders, low stock."""

    permission_classes = [IsStaffRole]

    def get(self, request):
        days = request.query_params.get("days", "30")
        days = int(days) if days in {"7", "30", "90", "365"} else 30
        key = zcache.make_key((zcache.DASHBOARD,), "dashboard", days)
        return zcache.cached_response(key, lambda: _build_dashboard(days), settings.CACHE_TTL_DASHBOARD)


def _range_from_params(params) -> a.Range:
    try:
        start = datetime.strptime(params.get("from", ""), "%Y-%m-%d").date()
        end = datetime.strptime(params.get("to", ""), "%Y-%m-%d").date()
    except ValueError:
        return a.last_days(30)
    if end < start:
        raise ValidationError({"to": ["'to' must be on or after 'from'."]})
    if (end - start).days > 366 * 2:
        raise ValidationError({"from": ["The range can be at most two years."]})
    return a.Range(start, end)


RANGE_PARAMS = [
    OpenApiParameter("from", str, description="YYYY-MM-DD (default: last 30 days)."),
    OpenApiParameter("to", str, description="YYYY-MM-DD."),
]


@extend_schema(
    tags=["admin-dashboard"],
    parameters=RANGE_PARAMS,
    responses=inline_serializer(name="Report", fields={"summary": ANY, "series": ANY, "products": ANY}),
)
class ReportsView(APIView):
    """Sales report for any date range (manager+)."""

    permission_classes = [IsManagerRole]

    def get(self, request):
        r = _range_from_params(request.query_params)

        def build():
            return {
                "range": {"from": r.start, "to": r.end, "days": r.days},
                "summary": _summary_with_trends(r),
                "series": a.series(r),
                "status_breakdown": a.status_breakdown(r),
                "payment_methods": a.payment_breakdown(r),
                "products": a.product_performance(r, limit=20),
                "categories": a.category_revenue(r),
                "customers": a.top_customers(r),
            }

        key = zcache.make_key((zcache.DASHBOARD,), "report", r.start, r.end)
        return zcache.cached_response(key, build, settings.CACHE_TTL_DASHBOARD)


@extend_schema(
    tags=["admin-dashboard"],
    parameters=[
        *RANGE_PARAMS,
        OpenApiParameter("type", str, enum=["orders", "sales", "products", "customers"], required=True),
    ],
    responses={(200, "text/csv"): str},
)
class ReportExportView(APIView):
    """Download a report as CSV (formula-injection safe)."""

    permission_classes = [IsManagerRole]

    def get(self, request):
        r = _range_from_params(request.query_params)
        kind = request.query_params.get("type", "orders")
        name = f"zengadget-{kind}-{r.start}-to-{r.end}.csv"
        if kind == "sales":
            rows = [["Period ending", "Orders", "Revenue"]]
            rows += [[p["date"], p["orders"], p["revenue"]] for p in a.series(r)]
        elif kind == "products":
            rows = [["Product", "Units", "Revenue", "Profit"]]
            rows += [
                [p["name"], p["units"], p["revenue"], p["profit"]]
                for p in a.product_performance(r, limit=None)
            ]
        elif kind == "customers":
            rows = [["Customer", "Phone", "Orders", "Spent"]]
            rows += [[c["name"], c["phone"], c["orders"], c["spent"]] for c in a.top_customers(r, limit=1000)]
        elif kind == "orders":
            rows = [
                [
                    "Order",
                    "Date",
                    "Customer",
                    "Phone",
                    "City",
                    "Status",
                    "Payment",
                    "Paid",
                    "Subtotal",
                    "Discount",
                    "Delivery",
                    "Total",
                ]
            ]
            for o in a.orders_in(r).order_by("-created_at").iterator(chunk_size=500):
                rows.append(
                    [
                        o.number,
                        timezone.localtime(o.created_at).strftime("%Y-%m-%d %H:%M"),
                        o.ship_name,
                        o.ship_phone,
                        o.ship_city,
                        o.status,
                        o.payment_method,
                        "yes" if o.paid else "no",
                        o.subtotal,
                        o.discount,
                        o.delivery,
                        o.total,
                    ]
                )
        else:
            raise ValidationError({"type": ["Use orders, sales, products or customers."]})
        return csv_response(name, rows)


# ---------------------------------------------------------------------------
# Notifications & search
# ---------------------------------------------------------------------------
class ActivitySerializer(serializers.ModelSerializer):
    class Meta:
        model = Activity
        fields = ["id", "type", "message", "read", "created_at"]


@extend_schema(
    tags=["admin-dashboard"],
    responses=inline_serializer(
        name="Notifications",
        fields={"unread": serializers.IntegerField(), "results": ActivitySerializer(many=True)},
    ),
)
class NotificationsView(APIView):
    """The 40 latest back-office events and the unread count."""

    permission_classes = [IsStaffRole]

    def get(self, request):
        latest = Activity.objects.all()[:40]
        return Response(
            {
                "unread": Activity.objects.filter(read=False).count(),
                "results": ActivitySerializer(latest, many=True).data,
            }
        )


@extend_schema(tags=["admin-dashboard"], request=None, responses={204: None})
class NotificationsReadAllView(APIView):
    permission_classes = [IsStaffRole]

    def post(self, request):
        Activity.objects.filter(read=False).update(read=True)
        return Response(status=204)


@extend_schema(
    tags=["admin-dashboard"],
    parameters=[OpenApiParameter("q", str, required=True)],
    responses=inline_serializer(
        name="AdminSearch", fields={"products": ANY, "orders": ANY, "customers": ANY}
    ),
)
class AdminSearchView(APIView):
    """Global admin search box: products, orders and customers (5 each)."""

    permission_classes = [IsStaffRole]

    def get(self, request):
        q = (request.query_params.get("q") or "").strip()[:60]
        if len(q) < 2:
            return Response({"products": [], "orders": [], "customers": []})
        products = Product.objects.filter(Q(name__icontains=q) | Q(sku__icontains=q)).values(
            "id", "name", "sku", "stock"
        )[:5]
        orders = Order.objects.filter(
            Q(number__icontains=q) | Q(ship_name__icontains=q) | Q(ship_phone__icontains=q)
        ).values("number", "ship_name", "total", "status")[:5]
        customers = Customer.objects.filter(
            Q(name__icontains=q) | Q(email__icontains=q) | Q(phone__icontains=q)
        ).values("id", "name", "email", "phone")[:5]
        return Response(
            {
                "products": list(products),
                "orders": [
                    {
                        "id": o["number"],
                        "customer_name": o["ship_name"],
                        "total": o["total"],
                        "status": o["status"],
                    }
                    for o in orders
                ],
                "customers": [{**c, "id": str(c["id"])} for c in customers],
            }
        )
