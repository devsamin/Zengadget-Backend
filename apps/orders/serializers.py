from rest_framework import serializers

from apps.cart.serializers import ItemIdsField
from apps.users.serializers import PhoneField

from .models import DeliveryArea, Order, OrderStatus, PaymentMethod


class ShippingSerializer(serializers.Serializer):
    """Frontend `ShippingInfo` (checkout form)."""

    name = serializers.CharField(max_length=150)
    phone = PhoneField()
    email = serializers.EmailField(required=False, allow_blank=True)
    address = serializers.CharField(min_length=10, max_length=255)
    city = serializers.CharField(max_length=60)
    area = serializers.ChoiceField(choices=DeliveryArea.choices)
    note = serializers.CharField(max_length=500, required=False, allow_blank=True)


class CheckoutSerializer(serializers.Serializer):
    shipping = ShippingSerializer()
    payment_method = serializers.ChoiceField(choices=PaymentMethod.choices)
    item_ids = ItemIdsField()


class OrderItemSerializer(serializers.Serializer):
    product_id = serializers.IntegerField(allow_null=True)
    variant_id = serializers.IntegerField(allow_null=True)
    name = serializers.CharField()
    image = serializers.CharField()
    variant_name = serializers.CharField()
    price = serializers.IntegerField()
    qty = serializers.IntegerField()
    line_total = serializers.SerializerMethodField()

    def get_line_total(self, item) -> int:
        return item.price * item.qty


class AdminOrderItemSerializer(OrderItemSerializer):
    cost = serializers.IntegerField()


class OrderEventSerializer(serializers.Serializer):
    status = serializers.CharField()
    at = serializers.DateTimeField(source="created_at")
    note = serializers.CharField()


class OrderShippingOut(serializers.Serializer):
    name = serializers.CharField(source="ship_name")
    phone = serializers.CharField(source="ship_phone")
    email = serializers.CharField(source="ship_email")
    address = serializers.CharField(source="ship_address")
    city = serializers.CharField(source="ship_city")
    area = serializers.CharField(source="ship_area")
    note = serializers.CharField(source="ship_note")


class OrderSerializer(serializers.ModelSerializer):
    """Frontend `Order` shape. `id` is the order number (ZG-10501)."""

    id = serializers.CharField(source="number")
    customer_id = serializers.UUIDField()
    shipping = OrderShippingOut(source="*")
    items = OrderItemSerializer(many=True)
    history = OrderEventSerializer(source="events", many=True)
    payment_status = serializers.SerializerMethodField()
    can_cancel = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = [
            "id",
            "customer_id",
            "shipping",
            "items",
            "subtotal",
            "discount",
            "delivery",
            "total",
            "coupon_code",
            "payment_method",
            "paid",
            "payment_status",
            "status",
            "history",
            "can_cancel",
            "created_at",
        ]

    def get_payment_status(self, order) -> str | None:
        payments = list(order.payments.all())  # prefetched
        return payments[0].status if payments else None

    def get_can_cancel(self, order) -> bool:
        return order.status == OrderStatus.PENDING


class OrderSummarySerializer(serializers.ModelSerializer):
    """List rows (account order history, admin table)."""

    id = serializers.CharField(source="number")
    customer_id = serializers.UUIDField()
    customer_name = serializers.CharField(source="ship_name")
    phone = serializers.CharField(source="ship_phone")
    city = serializers.CharField(source="ship_city")
    item_count = serializers.IntegerField(read_only=True, default=0)
    first_item = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = [
            "id",
            "customer_id",
            "customer_name",
            "phone",
            "city",
            "item_count",
            "first_item",
            "total",
            "payment_method",
            "paid",
            "status",
            "created_at",
        ]

    def get_first_item(self, order) -> dict | None:
        items = list(order.items.all())  # prefetched
        if not items:
            return None
        return {"name": items[0].name, "image": items[0].image}


class AdminOrderSerializer(OrderSerializer):
    items = AdminOrderItemSerializer(many=True)
    customer = serializers.SerializerMethodField()
    payments = serializers.SerializerMethodField()
    allowed_statuses = serializers.SerializerMethodField()

    class Meta(OrderSerializer.Meta):
        fields = [*OrderSerializer.Meta.fields, "customer", "payments", "allowed_statuses", "updated_at"]

    def get_customer(self, order) -> dict:
        c = order.customer
        return {
            "id": str(c.pk),
            "name": c.name,
            "email": c.email,
            "phone": c.phone,
            "status": c.status,
            "is_guest": c.is_guest,
        }

    def get_payments(self, order) -> list[dict]:
        return [
            {
                "tran_id": p.tran_id,
                "method": p.method,
                "amount": p.amount,
                "status": p.status,
                "bank_tran_id": p.bank_tran_id,
                "card_type": p.card_type,
                "risk_level": p.risk_level,
                "paid_at": p.paid_at,
                "created_at": p.created_at,
            }
            for p in order.payments.all()
        ]

    def get_allowed_statuses(self, order) -> list[str]:
        from .services import ALLOWED_TRANSITIONS

        return sorted(ALLOWED_TRANSITIONS[order.status], key=list(OrderStatus.values).index)


class StatusChangeSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=OrderStatus.choices)
    note = serializers.CharField(max_length=255, required=False, allow_blank=True)


class TrackOrderSerializer(serializers.Serializer):
    order_number = serializers.CharField(max_length=16)
    phone = PhoneField()


class TrackedOrderSerializer(serializers.ModelSerializer):
    """Public tracking: status and items only, no address or email."""

    id = serializers.CharField(source="number")
    items = OrderItemSerializer(many=True)
    history = OrderEventSerializer(source="events", many=True)

    class Meta:
        model = Order
        fields = ["id", "status", "payment_method", "paid", "items", "total", "history", "created_at"]


class PaymentStartSerializer(serializers.Serializer):
    status = serializers.CharField()
    redirect_url = serializers.URLField(allow_null=True)
    message = serializers.CharField(allow_blank=True)


class CheckoutResponseSerializer(serializers.Serializer):
    order = OrderSerializer()
    payment = PaymentStartSerializer(allow_null=True)
