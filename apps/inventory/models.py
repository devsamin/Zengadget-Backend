from django.conf import settings
from django.db import models


class InventoryLog(models.Model):
    """
    Append-only stock history (frontend `InventoryLog`). Every stock change writes one row in
    the same transaction as the change, so the history can always explain the current number.
    """

    product = models.ForeignKey("catalog.Product", on_delete=models.CASCADE, related_name="inventory_logs")
    variant = models.ForeignKey(
        "catalog.ProductVariant", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    change = models.IntegerField()
    stock_after = models.PositiveIntegerField(help_text="Product total stock after the change.")
    reason = models.CharField(max_length=160)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.product_id}: {self.change:+d} ({self.reason})"
