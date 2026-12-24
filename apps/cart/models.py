import uuid

from django.conf import settings
from django.db import models


class Cart(models.Model):
    """
    A shopping cart. Guests are identified by the cart's UUID, which the frontend keeps and
    sends back as the `X-Cart-Token` header. A signed-in customer has at most one cart.
    The UUID is unguessable (122 random bits), so it is safe to use as the guest credential.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.CASCADE, related_name="cart"
    )
    coupon_code = models.CharField(max_length=32, blank=True)
    reminder_sent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True, db_index=True)

    def __str__(self):
        return str(self.id)


class CartItem(models.Model):
    cart = models.ForeignKey(Cart, on_delete=models.CASCADE, related_name="items")
    product = models.ForeignKey("catalog.Product", on_delete=models.CASCADE, related_name="+")
    variant = models.ForeignKey(
        "catalog.ProductVariant", null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    qty = models.PositiveIntegerField(default=1)
    added_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["added_at", "id"]
        constraints = [
            # NULLS NOT DISTINCT: (cart, product, no variant) can also exist only once.
            models.UniqueConstraint(
                fields=["cart", "product", "variant"], name="cart_item_unique_line", nulls_distinct=False
            ),
            models.CheckConstraint(condition=models.Q(qty__gte=1), name="cart_item_qty_positive"),
        ]

    def __str__(self):
        return f"{self.qty} x product {self.product_id}"


class WishlistItem(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="wishlist")
    product = models.ForeignKey("catalog.Product", on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["user", "product"], name="wishlist_unique_product")]

    def __str__(self):
        return f"{self.user_id} -> product {self.product_id}"
