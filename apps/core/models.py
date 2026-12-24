from django.db import models


class TimeStampedModel(models.Model):
    """Abstract base adding created/updated timestamps."""

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class SingletonModel(models.Model):
    """A table that always holds exactly one row (pk=1), e.g. store settings."""

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):  # the single row is never deleted
        return 0, {}

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class Activity(models.Model):
    """
    The admin notification feed ("New order ZG-10501 from Tanvir", "Stock low for ...").
    Matches the frontend `Activity` type. One shared feed for the whole back office.
    """

    class Type(models.TextChoices):
        ORDER = "order", "Order"
        PRODUCT = "product", "Product"
        CUSTOMER = "customer", "Customer"
        REVIEW = "review", "Review"
        INVENTORY = "inventory", "Inventory"
        MARKETING = "marketing", "Marketing"

    type = models.CharField(max_length=16, choices=Type.choices)
    message = models.CharField(max_length=255)
    read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name_plural = "activities"

    def __str__(self):
        return self.message
