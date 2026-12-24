from django.db import IntegrityError, transaction
from django.db.models import Avg, Count
from rest_framework.exceptions import ValidationError

from apps.catalog.models import Product
from apps.core import activity
from apps.orders.models import OrderItem, OrderStatus
from utils import cache as zcache

from .models import Review


def has_purchased(user, product: Product) -> bool:
    """Verified buyer = a DELIVERED order of this customer contains the product."""
    return OrderItem.objects.filter(
        product=product, order__customer__user=user, order__status=OrderStatus.DELIVERED
    ).exists()


@transaction.atomic
def submit_review(*, user, product: Product, rating: int, title: str, comment: str) -> Review:
    if Review.objects.filter(user=user, product=product).exists():
        raise ValidationError(
            {"product": ["You have already reviewed this product."]}, code="already_reviewed"
        )
    try:
        with transaction.atomic():
            review = Review.objects.create(
                product=product,
                user=user,
                author=user.full_name or user.email.split("@")[0],
                rating=rating,
                title=title,
                comment=comment,
                verified=has_purchased(user, product),
            )
    except IntegrityError:
        raise ValidationError(
            {"product": ["You have already reviewed this product."]}, code="already_reviewed"
        ) from None
    activity.record("review", f"{review.author} left a review awaiting approval")
    return review


def refresh_rating(product_id: int) -> None:
    """Recompute the stored average from APPROVED reviews (used for display and 'Top rated')."""
    stats = Review.objects.filter(product_id=product_id, status=Review.Status.APPROVED).aggregate(
        avg=Avg("rating"), n=Count("id")
    )
    Product.objects.filter(pk=product_id).update(rating=round(stats["avg"] or 0, 2), review_count=stats["n"])
    zcache.bump_after_commit(zcache.CATALOG, zcache.CONTENT)


@transaction.atomic
def set_status(*, review: Review, status: str) -> Review:
    review.status = status
    review.save(update_fields=["status"])
    refresh_rating(review.product_id)
    return review


@transaction.atomic
def delete_review(review: Review) -> None:
    product_id = review.product_id
    review.delete()
    refresh_rating(product_id)
