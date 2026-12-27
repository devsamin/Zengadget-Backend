from django.conf import settings
from django.db import models
from django.db.models import F, Q


class OrderStatus(models.TextChoices):
    PENDING = "Pending", "Pending"
    CONFIRMED = "Confirmed", "Confirmed"
    PROCESSING = "Processing", "Processing"
    SHIPPED = "Shipped", "Shipped"
    DELIVERED = "Delivered", "Delivered"
    CANCELLED = "Cancelled", "Cancelled"
    RETURNED = "Returned", "Returned"


class PaymentMethod(models.TextChoices):
    COD = "cod", "Cash on Delivery"
    BKASH = "bkash", "bKash"
    NAGAD = "nagad", "Nagad"
    CARD = "card", "Debit / Credit Card"


ONLINE_METHODS = {PaymentMethod.BKASH, PaymentMethod.NAGAD, PaymentMethod.CARD}
# Statuses that put the stock back and do not count as revenue.
RELEASED_STATUSES = {OrderStatus.CANCELLED, OrderStatus.RETURNED}


class DeliveryArea(models.TextChoices):
    INSIDE = "inside", "Inside Dhaka"
    OUTSIDE = "outside", "Outside Dhaka"


class Order(models.Model):
    """
    A placed order. Everything the customer saw at checkout (prices, names, address) is
    copied in ("snapshot"), so later product edits never change an old order or invoice.
    """

    number = models.CharField(max_length=16, unique=True)  # "ZG-10501" (from a PostgreSQL sequence)
    customer = models.ForeignKey("users.Customer", on_delete=models.PROTECT, related_name="orders")
    # Shipping snapshot (frontend `ShippingInfo`)
    ship_name = models.CharField(max_length=150)
    ship_phone = models.CharField(max_length=14)
    ship_email = models.EmailField(blank=True)
    ship_address = models.CharField(max_length=255)
    ship_city = models.CharField(max_length=60)
    ship_area = models.CharField(max_length=8, choices=DeliveryArea.choices)
    ship_note = models.CharField(max_length=500, blank=True)
    # Money, whole Taka
    subtotal = models.PositiveIntegerField()
    discount = models.PositiveIntegerField(default=0)
    delivery = models.PositiveIntegerField(default=0)
    total = models.PositiveIntegerField()
    coupon_code = models.CharField(max_length=32, blank=True)
    payment_method = models.CharField(max_length=8, choices=PaymentMethod.choices)
    paid = models.BooleanField(default=False)
    paid_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=12, choices=OrderStatus.choices, default=OrderStatus.PENDING)
    # Client-generated key from the `Idempotency-Key` header: a retried or double-clicked
    # checkout returns the first order instead of creating a second one.
    idempotency_key = models.CharField(max_length=64, null=True, blank=True, unique=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=Q(total=F("subtotal") - F("discount") + F("delivery")),
                name="orders_order_total_matches_parts",
            ),
            models.CheckConstraint(
                condition=Q(discount__lte=F("subtotal")), name="orders_order_discount_le_subtotal"
            ),
        ]
        indexes = [
            models.Index(fields=["status", "-created_at"]),
            models.Index(fields=["customer", "-created_at"]),
            models.Index(fields=["payment_method", "paid", "status"]),
        ]

    def __str__(self):
        return self.number

    @property
    def is_online_payment(self) -> bool:
        return self.payment_method in ONLINE_METHODS


class OrderItem(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="items")
    # SET_NULL: deleting a product must not delete sales history; the snapshot below remains.
    product = models.ForeignKey(
        "catalog.Product", null=True, blank=True, on_delete=models.SET_NULL, related_name="order_items"
    )
    variant = models.ForeignKey(
        "catalog.ProductVariant", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    name = models.CharField(max_length=200)
    image = models.CharField(max_length=500, blank=True)
    variant_name = models.CharField(max_length=80, blank=True)
    price = models.PositiveIntegerField(help_text="Unit price paid.")
    cost = models.PositiveIntegerField(default=0, help_text="Unit cost at the time (profit reports).")
    qty = models.PositiveIntegerField()

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return f"{self.qty} x {self.name}"

    @property
    def line_total(self) -> int:
        return self.price * self.qty


class OrderEvent(models.Model):
    """Status history shown on the order timeline (frontend `OrderEvent`)."""

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="events")
    status = models.CharField(max_length=12, choices=OrderStatus.choices)
    note = models.CharField(max_length=255, blank=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return f"{self.order_id}: {self.status}"
