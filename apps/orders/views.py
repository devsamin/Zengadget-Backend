from datetime import datetime, time

from django.db.models import Count, Prefetch, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.cart.services import get_cart
from apps.payments.models import Payment
from utils.permissions import IsStaffRole

from . import services
from .models import ONLINE_METHODS, Order, OrderStatus, PaymentMethod
from .serializers import (
    AdminOrderSerializer,
    CheckoutResponseSerializer,
    CheckoutSerializer,
    OrderSerializer,
    OrderSummarySerializer,
    StatusChangeSerializer,
    TrackedOrderSerializer,
    TrackOrderSerializer,
)


def order_queryset():
    return Order.objects.select_related("customer").prefetch_related(
        "items",
        "events",
        Prefetch("payments", queryset=Payment.objects.order_by("-created_at")),
    )


def summary_queryset():
    return Order.objects.annotate(item_count=Count("items")).prefetch_related("items")


# ---------------------------------------------------------------------------
# Checkout
# ---------------------------------------------------------------------------
@extend_schema(
    tags=["checkout"],
    request=CheckoutSerializer,
    responses={201: CheckoutResponseSerializer, 200: CheckoutResponseSerializer},
    parameters=[
        OpenApiParameter("X-Cart-Token", str, location=OpenApiParameter.HEADER, required=False),
        OpenApiParameter(
            "Idempotency-Key",
            str,
            location=OpenApiParameter.HEADER,
            required=False,
            description="A random UUID per checkout attempt. A retry with this key returns the same order; "
            "using it for other cart lines answers 409 `idempotency_key_reused`.",
        ),
    ],
)
class CheckoutView(APIView):
    """
    Place an order from the current cart (guest or signed in). Prices are recalculated on the
    server. For bKash/Nagad/card the response includes `payment.redirectUrl` (SSLCommerz).
    """

    permission_classes = [AllowAny]
    throttle_scope = "checkout"

    def post(self, request):
        serializer = CheckoutSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        user = request.user if request.user.is_authenticated else None
        cart = get_cart(user_id=user.pk if user else None, token=request.headers.get("X-Cart-Token"))
        key = (request.headers.get("Idempotency-Key") or "").strip()[:64] or None

        order, created = services.place_order(
            user=user,
            cart=cart,
            shipping=data["shipping"],
            payment_method=data["payment_method"],
            idempotency_key=key,
            item_ids=data.get("item_ids"),
        )

        payment = None
        if order.payment_method in ONLINE_METHODS and not order.paid:
            # Outside the checkout transaction: never hold database locks during an HTTP call.
            from apps.payments.services import start_payment

            payment = start_payment(order)
        order = order_queryset().get(pk=order.pk)
        return Response(
            {"order": OrderSerializer(order).data, "payment": payment},
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


# ---------------------------------------------------------------------------
# My orders
# ---------------------------------------------------------------------------
@extend_schema(tags=["checkout"])
class MyOrderListView(generics.ListAPIView):
    """The signed-in customer's orders, newest first."""

    serializer_class = OrderSummarySerializer
    permission_classes = [IsAuthenticated]
    filter_backends = []

    def get_queryset(self):
        # Filtering by owner is what stops one customer reading another's orders (IDOR).
        return summary_queryset().filter(customer__user=self.request.user).order_by("-created_at")


@extend_schema(tags=["checkout"], responses=OrderSerializer)
class MyOrderDetailView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, number):
        order = get_object_or_404(order_queryset(), number=number, customer__user=request.user)
        return Response(OrderSerializer(order).data)


@extend_schema(tags=["checkout"], request=None, responses=OrderSerializer)
class MyOrderCancelView(APIView):
    """Customers can cancel only while the order is still Pending."""

    permission_classes = [IsAuthenticated]

    def post(self, request, number):
        order = get_object_or_404(
            Order.objects.select_related("customer"), number=number, customer__user=request.user
        )
        services.cancel_by_customer(order=order, user=request.user)
        return Response(OrderSerializer(order_queryset().get(pk=order.pk)).data)


@extend_schema(tags=["checkout"], request=TrackOrderSerializer, responses=TrackedOrderSerializer)
class TrackOrderView(APIView):
    """Track an order with its number and the phone number used at checkout (no login)."""

    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_scope = "order_track"

    def post(self, request):
        serializer = TrackOrderSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        number = serializer.validated_data["order_number"].strip().upper()
        if not number.startswith("ZG-"):
            number = f"ZG-{number}"
        # Same 404 for "no such order" and "wrong phone": no way to probe order numbers.
        order = get_object_or_404(
            order_queryset(), number=number, ship_phone=serializer.validated_data["phone"]
        )
        return Response(TrackedOrderSerializer(order).data)


# ---------------------------------------------------------------------------
# Admin
# ---------------------------------------------------------------------------
def _date_bound(value: str, end: bool):
    try:
        day = datetime.strptime(value, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None
    return timezone.make_aware(datetime.combine(day, time.max if end else time.min))


@extend_schema(
    tags=["admin-sales"],
    parameters=[
        OpenApiParameter("search", str, description="Order number, customer name or phone."),
        OpenApiParameter("status", str, enum=OrderStatus.values),
        OpenApiParameter("paymentMethod", str, enum=PaymentMethod.values),
        OpenApiParameter("paid", bool),
        OpenApiParameter("customer", str, description="Customer id (UUID)."),
        OpenApiParameter("from", str, description="YYYY-MM-DD (Dhaka time)."),
        OpenApiParameter("to", str, description="YYYY-MM-DD (Dhaka time)."),
    ],
)
class AdminOrderListView(generics.ListAPIView):
    serializer_class = OrderSummarySerializer
    permission_classes = [IsStaffRole]
    filter_backends = []

    def get_queryset(self):
        qs = summary_queryset().order_by("-created_at")
        p = self.request.query_params
        if search := (p.get("search") or "").strip():
            qs = qs.filter(
                Q(number__icontains=search) | Q(ship_name__icontains=search) | Q(ship_phone__icontains=search)
            )
        if p.get("status") in OrderStatus.values:
            qs = qs.filter(status=p["status"])
        if p.get("paymentMethod") in PaymentMethod.values:
            qs = qs.filter(payment_method=p["paymentMethod"])
        if p.get("paid") in ("true", "false"):
            qs = qs.filter(paid=p["paid"] == "true")
        if p.get("customer"):
            qs = qs.filter(customer_id=p["customer"]) if len(p["customer"]) == 36 else qs.none()
        if start := _date_bound(p.get("from"), end=False):
            qs = qs.filter(created_at__gte=start)
        if end := _date_bound(p.get("to"), end=True):
            qs = qs.filter(created_at__lte=end)
        return qs


@extend_schema(tags=["admin-sales"], responses=AdminOrderSerializer)
class AdminOrderDetailView(APIView):
    permission_classes = [IsStaffRole]

    def get(self, request, number):
        return Response(AdminOrderSerializer(get_object_or_404(order_queryset(), number=number)).data)


@extend_schema(tags=["admin-sales"], request=StatusChangeSerializer, responses=AdminOrderSerializer)
class AdminOrderStatusView(APIView):
    """Move an order along Pending → Confirmed → Processing → Shipped → Delivered (or Cancel/Return)."""

    permission_classes = [IsStaffRole]

    def post(self, request, number):
        order = get_object_or_404(Order, number=number)
        serializer = StatusChangeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        services.set_status(
            order=order,
            status=serializer.validated_data["status"],
            note=serializer.validated_data.get("note", ""),
            actor=request.user,
        )
        return Response(AdminOrderSerializer(order_queryset().get(pk=order.pk)).data)
