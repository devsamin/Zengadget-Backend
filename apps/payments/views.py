import logging
from urllib.parse import urlencode

from django.conf import settings
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import OpenApiParameter, extend_schema, inline_serializer
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.orders.models import ONLINE_METHODS, Order, OrderStatus
from apps.orders.serializers import PaymentStartSerializer
from apps.users.models import normalise_phone
from apps.users.serializers import PhoneField
from utils.integrations.sslcommerz import GatewayError

from . import services
from .models import Payment

logger = logging.getLogger(__name__)


class GatewayCallbackView(APIView):
    """SSLCommerz posts application/x-www-form-urlencoded data, without our JWT."""

    authentication_classes = []
    permission_classes = [AllowAny]
    parser_classes = [FormParser, MultiPartParser]
    throttle_classes = []

    def form(self, request) -> tuple[str, str]:
        return (request.data.get("tran_id") or "")[:40], (request.data.get("val_id") or "")[:100]

    @staticmethod
    def order_number(tran_id: str) -> str:
        return tran_id.rsplit("-", 1)[0] if tran_id.count("-") >= 2 else ""

    def to_frontend(self, tran_id: str, result: str):
        query = urlencode({"order": self.order_number(tran_id), "payment": result})
        return HttpResponseRedirect(f"{settings.FRONTEND_URL}/checkout/success?{query}", status=303)


@extend_schema(tags=["payments"], request=None, responses={200: None})
class IPNView(GatewayCallbackView):
    """Instant Payment Notification (server to server). The only fully trusted completion path."""

    def post(self, request):
        tran_id, val_id = self.form(request)
        if tran_id and val_id:
            try:
                services.confirm(tran_id=tran_id, val_id=val_id)
            except GatewayError:
                # Non-2xx makes SSLCommerz retry the IPN later; the reconcile job is the safety net.
                return Response({"status": "retry"}, status=503)
        return Response({"status": "received"})


@extend_schema(tags=["payments"], request=None, responses={303: None})
class SuccessView(GatewayCallbackView):
    """The customer's browser lands here after paying. We validate ourselves, then redirect to the shop."""

    def post(self, request):
        tran_id, val_id = self.form(request)
        result = "pending"
        if tran_id and val_id:
            try:
                payment = services.confirm(tran_id=tran_id, val_id=val_id)
                if payment and payment.status == Payment.Status.PAID:
                    result = "paid"
            except GatewayError:
                result = "pending"  # IPN / reconciliation will finish it
        return self.to_frontend(tran_id, result)


@extend_schema(tags=["payments"], request=None, responses={303: None})
class FailView(GatewayCallbackView):
    def post(self, request):
        tran_id, _ = self.form(request)
        services.mark_closed(tran_id=tran_id, status=Payment.Status.FAILED)
        return self.to_frontend(tran_id, "failed")


@extend_schema(tags=["payments"], request=None, responses={303: None})
class CancelView(GatewayCallbackView):
    def post(self, request):
        tran_id, _ = self.form(request)
        services.mark_closed(tran_id=tran_id, status=Payment.Status.CANCELLED)
        return self.to_frontend(tran_id, "cancelled")


class OrderAccessSerializer(serializers.Serializer):
    order_number = serializers.CharField(max_length=16)
    phone = PhoneField(required=False, help_text="Required for guest orders.")


def _authorised_order(request, number: str, phone: str | None) -> Order:
    order = get_object_or_404(Order.objects.select_related("customer"), number=number.strip().upper())
    user = request.user if request.user and request.user.is_authenticated else None
    owner = user is not None and order.customer.user_id == user.pk
    if not owner and not (phone and normalise_phone(phone) == order.ship_phone):
        raise PermissionDenied("You cannot pay for this order.")
    return order


@extend_schema(tags=["payments"], request=OrderAccessSerializer, responses=PaymentStartSerializer)
class InitPaymentView(APIView):
    """Start (or retry) online payment for an unpaid bKash/Nagad/card order. Guests send the phone."""

    permission_classes = [AllowAny]
    throttle_scope = "checkout"

    def post(self, request):
        serializer = OrderAccessSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        order = _authorised_order(
            request, serializer.validated_data["order_number"], serializer.validated_data.get("phone")
        )
        if order.payment_method not in ONLINE_METHODS:
            raise ValidationError({"order_number": ["This order is cash on delivery."]})
        if order.status != OrderStatus.PENDING or order.paid:
            raise ValidationError({"order_number": ["This order cannot be paid online any more."]})
        return Response(services.start_payment(order))


@extend_schema(
    tags=["payments"],
    parameters=[OpenApiParameter("phone", str, description="Required for guest orders.")],
    responses=inline_serializer(
        name="PaymentStatus",
        fields={
            "order_number": serializers.CharField(),
            "paid": serializers.BooleanField(),
            "order_status": serializers.CharField(),
            "payment_status": serializers.CharField(allow_null=True),
            "total": serializers.IntegerField(),
        },
    ),
)
class PaymentStatusView(APIView):
    """Polled by the "thank you" page after the gateway redirect."""

    permission_classes = [AllowAny]

    def get(self, request, number):
        order = _authorised_order(request, number, request.query_params.get("phone"))
        latest = order.payments.order_by("-created_at").first()
        return Response(
            {
                "order_number": order.number,
                "paid": order.paid,
                "order_status": order.status,
                "payment_status": latest.status if latest else None,
                "total": order.total,
            }
        )
