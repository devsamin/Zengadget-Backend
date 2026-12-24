"""
Catalogue: categories (a tree), brands, products and their variants.

Money is stored as whole Bangladeshi Taka in integer columns. The frontend rounds every
price to whole Taka (`Math.round`), SSLCommerz accepts whole amounts, and integers can never
produce floating-point rounding errors.
"""

from django.contrib.postgres.indexes import GinIndex
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower


class Category(models.Model):
    name = models.CharField(max_length=120)
    slug = models.SlugField(max_length=140, unique=True)
    description = models.TextField(blank=True)
    image = models.URLField(max_length=500, blank=True)
    icon = models.CharField(max_length=60, blank=True, help_text="Lucide icon name, e.g. Headphones.")
    parent = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="children"
    )
    visible = models.BooleanField(default=True)
    position = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["position", "name"]
        verbose_name_plural = "categories"

    def __str__(self):
        return self.name


class Brand(models.Model):
    name = models.CharField(max_length=120)
    slug = models.SlugField(max_length=140, unique=True)
    logo = models.URLField(max_length=500, blank=True)
    description = models.TextField(blank=True)
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Product(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        DRAFT = "draft", "Draft"
        ARCHIVED = "archived", "Archived"

    name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=220, unique=True)
    sku = models.CharField(max_length=64)
    brand = models.ForeignKey(Brand, on_delete=models.PROTECT, related_name="products")
    category = models.ForeignKey(Category, on_delete=models.PROTECT, related_name="products")
    # Ordered list of image URLs (Cloudinary or /images/...). Always read together with the
    # product and never queried on their own, so a JSON array is simpler than a table.
    images = models.JSONField(default=list, blank=True)
    short_description = models.CharField(max_length=300, blank=True)
    description = models.TextField(blank=True)
    features = models.JSONField(default=list, blank=True)  # ["ProMotion 120Hz display", ...]
    specifications = models.JSONField(default=list, blank=True)  # [{"label": "Chip", "value": "A15"}]
    warranty = models.CharField(max_length=120, blank=True)
    regular_price = models.PositiveIntegerField()
    sale_price = models.PositiveIntegerField(null=True, blank=True)
    cost_price = models.PositiveIntegerField(default=0)
    # Units on hand. With variants this is kept equal to the sum of the variants' stock.
    stock = models.PositiveIntegerField(default=0)
    variant_label = models.CharField(max_length=40, blank=True, help_text='e.g. "Storage" or "Color".')
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)
    featured = models.BooleanField(default=False)
    best_seller = models.BooleanField(default=False)
    new_arrival = models.BooleanField(default=False)
    sold = models.PositiveIntegerField(default=0)
    # Denormalised from approved reviews (updated on moderation) so "Top rated" sorting needs
    # no join over the reviews table.
    rating = models.DecimalField(max_digits=3, decimal_places=2, default=0)
    review_count = models.PositiveIntegerField(default=0)
    low_stock_alerted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(Lower("sku"), name="catalog_product_sku_ci_unique"),
            models.CheckConstraint(
                condition=Q(sale_price__isnull=True) | Q(sale_price__lte=models.F("regular_price")),
                name="catalog_product_sale_le_regular",
            ),
        ]
        indexes = [
            models.Index(fields=["status", "category"]),
            models.Index(fields=["status", "brand"]),
            models.Index(fields=["-sold"]),
            GinIndex(fields=["name"], name="catalog_product_name_trgm", opclasses=["gin_trgm_ops"]),
        ]

    def __str__(self):
        return self.name


class ProductVariant(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="variants")
    name = models.CharField(max_length=80)
    price_delta = models.IntegerField(default=0, help_text="Added to the product price (can be negative).")
    stock = models.PositiveIntegerField(default=0)
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["position", "id"]
        constraints = [
            models.UniqueConstraint(fields=["product", "name"], name="catalog_variant_name_unique"),
        ]

    def __str__(self):
        return f"{self.product.name} / {self.name}"
