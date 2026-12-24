from django.db import models


class Payment(models.Model):
    """
    One online payment attempt for an order (SSLCommerz). A customer may retry after a failed
    attempt, so an order can have several rows; at most one ends up PAID.

    `tran_id` is OUR unique id sent to SSLCommerz. The gateway echoes it back in the IPN, which
    is how we find the row. The order is only marked paid after we validate `val_id` with
    SSLCommerz's server (never because the browser was redirected to a success page).
    """

    class Status(models.TextChoices):
        INITIATED = "initiated", "Initiated"
        PAID = "paid", "Paid"
        FAILED = "failed", "Failed"
        CANCELLED = "cancelled", "Cancelled"
        EXPIRED = "expired", "Expired"
        REFUND_PENDING = "refund_pending", "Refund pending"
        REFUNDED = "refunded", "Refunded"

    order = models.ForeignKey("orders.Order", on_delete=models.PROTECT, related_name="payments")
    tran_id = models.CharField(max_length=40, unique=True)
    method = models.CharField(max_length=8)
    amount = models.PositiveIntegerField()
    currency = models.CharField(max_length=3, default="BDT")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.INITIATED, db_index=True)
    gateway_url = models.URLField(max_length=500, blank=True)
    session_key = models.CharField(max_length=100, blank=True)
    val_id = models.CharField(max_length=100, blank=True)
    bank_tran_id = models.CharField(max_length=100, blank=True)
    card_type = models.CharField(max_length=60, blank=True)
    risk_level = models.CharField(max_length=4, blank=True)
    # Last validated gateway response, for support and audits (contains no card numbers).
    gateway_response = models.JSONField(default=dict, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            # Database-level guarantee: an order can never be paid twice.
            models.UniqueConstraint(
                fields=["order"], condition=models.Q(status="paid"), name="payments_one_paid_per_order"
            ),
        ]

    def __str__(self):
        return f"{self.tran_id} ({self.status})"
