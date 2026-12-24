from django.db import models

from apps.core.models import SingletonModel


def default_social():
    return {"facebook": "", "instagram": "", "youtube": "", "tiktok": ""}


def default_seo():
    return {"title": "", "description": "", "keywords": ""}


def default_admin():
    return {"name": "Store Owner", "email": "", "role": "Administrator"}


def default_footer():
    return {"about": "", "columns": [], "copyright": "All rights reserved."}


class StoreSettings(SingletonModel):
    """
    One row of store-wide settings (frontend `StoreSettings`).

    Values used by business rules (delivery charges, enabled payment methods) are real
    columns. Display-only groups (social links, SEO, owner card) are JSON because nothing
    ever filters or joins on them.
    """

    store_name = models.CharField(max_length=80, default="ZenGadget")
    tagline = models.CharField(max_length=120, default="Smart Gadgets. Smarter Living.")
    logo = models.URLField(max_length=500, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=30, blank=True)
    whatsapp = models.CharField(max_length=20, blank=True)
    address = models.CharField(max_length=255, blank=True)
    hours = models.CharField(max_length=120, blank=True)
    currency = models.CharField(max_length=4, default="৳")
    delivery_inside = models.PositiveIntegerField(default=70, help_text="Delivery charge inside Dhaka.")
    delivery_outside = models.PositiveIntegerField(default=130, help_text="Delivery charge outside Dhaka.")
    free_delivery_threshold = models.PositiveIntegerField(default=5000, help_text="0 = never free.")
    payment_cod = models.BooleanField(default=True)
    payment_bkash = models.BooleanField(default=True)
    payment_nagad = models.BooleanField(default=True)
    payment_card = models.BooleanField(default=True)
    return_policy = models.TextField(blank=True)
    refund_policy = models.TextField(blank=True)
    privacy_policy = models.TextField(blank=True)
    terms = models.TextField(blank=True)
    social = models.JSONField(default=default_social)
    seo = models.JSONField(default=default_seo)
    admin = models.JSONField(default=default_admin)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = "store settings"

    def __str__(self):
        return "Store settings"

    def payment_enabled(self, method: str) -> bool:
        return bool(getattr(self, f"payment_{method}", False))


class SiteContent(SingletonModel):
    """Announcement bar and footer (frontend `SiteContent`, minus home sections)."""

    announcement_active = models.BooleanField(default=True)
    announcement_messages = models.JSONField(default=list, blank=True)
    footer = models.JSONField(default=default_footer)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return "Site content"


class HomeSection(models.Model):
    """One block on the home page. The admin reorders and toggles them."""

    class Type(models.TextChoices):
        CATEGORIES = "categories", "Popular categories"
        FLASH = "flash", "Flash deals"
        NEW_ARRIVALS = "newArrivals", "New arrivals"
        PROMO = "promo", "Promotional banners"
        BEST_SELLERS = "bestSellers", "Best sellers"
        FEATURED = "featured", "Featured products"
        CATEGORY = "category", "Category product row"
        WIDE = "wide", "Wide banner"
        BRANDS = "brands", "Brand showcase"
        REVIEWS = "reviews", "Customer reviews"
        NEWSLETTER = "newsletter", "Newsletter signup"

    type = models.CharField(max_length=16, choices=Type.choices)
    title = models.CharField(max_length=120)
    category = models.ForeignKey(
        "catalog.Category", null=True, blank=True, on_delete=models.CASCADE, related_name="home_sections"
    )
    active = models.BooleanField(default=True)
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["position", "id"]

    def __str__(self):
        return self.title


class ContactMessage(models.Model):
    """Messages from the storefront contact form (read in Django admin)."""

    name = models.CharField(max_length=120)
    email = models.EmailField()
    phone = models.CharField(max_length=20, blank=True)
    subject = models.CharField(max_length=160, blank=True)
    message = models.TextField(max_length=4000)
    handled = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.name}: {self.subject or self.message[:40]}"
