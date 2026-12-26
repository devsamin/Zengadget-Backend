from datetime import datetime, time

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower
from django.utils import timezone

from apps.core.models import SingletonModel


class Coupon(models.Model):
    class Type(models.TextChoices):
        PERCENT = "percent", "Percent"
        FIXED = "fixed", "Fixed amount"

    code = models.CharField(max_length=32, unique=True, help_text="Stored in upper case.")
    description = models.CharField(max_length=200, blank=True)
    type = models.CharField(max_length=8, choices=Type.choices)
    value = models.PositiveIntegerField()
    min_spend = models.PositiveIntegerField(default=0)
    max_discount = models.PositiveIntegerField(default=0, help_text="Cap for percent coupons; 0 = no cap.")
    # Valid until the END of this day in Bangladesh time (frontend: `${expiresAt}T23:59:59+06:00`).
    expires_at = models.DateField()
    active = models.BooleanField(default=True)
    used = models.PositiveIntegerField(default=0)
    usage_limit = models.PositiveIntegerField(
        null=True, blank=True, help_text="Total uses; empty = unlimited."
    )
    per_customer_limit = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=~Q(type="percent") | Q(value__lte=100), name="marketing_coupon_percent_le_100"
            ),
        ]

    def __str__(self):
        return self.code

    def save(self, *args, **kwargs):
        self.code = self.code.strip().upper()
        super().save(*args, **kwargs)

    @property
    def expires_at_moment(self) -> datetime:
        tz = timezone.get_default_timezone()  # Asia/Dhaka
        return timezone.make_aware(datetime.combine(self.expires_at, time(23, 59, 59)), tz)


class DiscountRule(models.Model):
    """Automatic % off every product of a brand or category (and its sub-categories)."""

    class Scope(models.TextChoices):
        CATEGORY = "category", "Category"
        BRAND = "brand", "Brand"

    name = models.CharField(max_length=120)
    scope = models.CharField(max_length=8, choices=Scope.choices)
    # Real foreign keys (not a generic "target id") so the database guarantees the target
    # exists and the rule disappears with it.
    category = models.ForeignKey(
        "catalog.Category", null=True, blank=True, on_delete=models.CASCADE, related_name="discount_rules"
    )
    brand = models.ForeignKey(
        "catalog.Brand", null=True, blank=True, on_delete=models.CASCADE, related_name="discount_rules"
    )
    percent = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(90)])
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(scope="category", category__isnull=False, brand__isnull=True)
                    | Q(scope="brand", brand__isnull=False, category__isnull=True)
                ),
                name="marketing_discount_target_matches_scope",
            ),
        ]

    def __str__(self):
        return self.name

    @property
    def target_id(self):
        return self.brand_id if self.scope == self.Scope.BRAND else self.category_id


class FlashSale(SingletonModel):
    active = models.BooleanField(default=False)
    title = models.CharField(max_length=120, default="Flash deals")
    subtitle = models.CharField(max_length=200, blank=True)
    ends_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.title

    @property
    def is_live(self) -> bool:
        return bool(self.active and self.ends_at and self.ends_at > timezone.now())


class FlashSaleItem(models.Model):
    flash_sale = models.ForeignKey(FlashSale, on_delete=models.CASCADE, related_name="items")
    product = models.OneToOneField("catalog.Product", on_delete=models.CASCADE, related_name="flash_item")
    price = models.PositiveIntegerField()
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["position", "id"]

    def __str__(self):
        return f"{self.product} @ {self.price}"


class Banner(models.Model):
    class Placement(models.TextChoices):
        HERO = "hero", "Hero slider"
        PROMO = "promo", "Promo card"
        WIDE = "wide", "Wide banner"

    class Theme(models.TextChoices):
        DARK = "dark", "Dark"
        LIME = "lime", "Lime"
        LIGHT = "light", "Light"

    placement = models.CharField(max_length=8, choices=Placement.choices)
    eyebrow = models.CharField(max_length=80, blank=True)
    title = models.CharField(max_length=120)
    subtitle = models.CharField(max_length=240, blank=True)
    cta_label = models.CharField(max_length=40, blank=True)
    href = models.CharField(max_length=300, blank=True)
    image = models.URLField(max_length=500, blank=True)
    theme = models.CharField(max_length=8, choices=Theme.choices, default=Theme.DARK)
    active = models.BooleanField(default=True)
    order = models.PositiveSmallIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["placement", "order", "id"]

    def __str__(self):
        return self.title


class Subscriber(models.Model):
    email = models.EmailField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(Lower("email"), name="marketing_subscriber_email_ci_unique")]

    def __str__(self):
        return self.email


class CouponRedemption(models.Model):
    """One row per order that used a coupon: enforces per-customer limits and keeps history."""

    coupon = models.ForeignKey(Coupon, on_delete=models.CASCADE, related_name="redemptions")
    customer = models.ForeignKey(
        "users.Customer", on_delete=models.CASCADE, related_name="coupon_redemptions"
    )
    order = models.OneToOneField("orders.Order", on_delete=models.CASCADE, related_name="coupon_redemption")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["coupon", "customer"])]

    def __str__(self):
        return f"{self.coupon_id} on order {self.order_id}"
