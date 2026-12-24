from dataclasses import dataclass

from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.catalog.pricing import round_half_up
from apps.core import activity
from utils import cache as zcache
from utils.money import taka

from .models import Coupon, CouponRedemption, FlashSale, FlashSaleItem, Subscriber


@dataclass
class CouponResult:
    ok: bool
    discount: int
    message: str


def find_coupon(code: str) -> Coupon | None:
    return Coupon.objects.filter(code=(code or "").strip().upper()).first() if code else None


def evaluate_coupon(coupon: Coupon | None, subtotal: int, *, customer=None, now=None) -> CouponResult:
    """Port of the frontend's `evaluateCoupon` plus server-only usage limits."""
    now = now or timezone.now()

    def fail(message: str) -> CouponResult:
        return CouponResult(False, 0, message)

    if coupon is None:
        return fail("That coupon code does not exist.")
    if not coupon.active:
        return fail("This coupon is no longer active.")
    if coupon.expires_at_moment < now:
        return fail("This coupon has expired.")
    if coupon.usage_limit is not None and coupon.used >= coupon.usage_limit:
        return fail("This coupon has reached its usage limit.")
    if (
        customer is not None
        and coupon.per_customer_limit is not None
        and CouponRedemption.objects.filter(coupon=coupon, customer=customer).count()
        >= coupon.per_customer_limit
    ):
        return fail("You have already used this coupon.")
    if subtotal < coupon.min_spend:
        return fail(f"Spend at least {taka(coupon.min_spend)} to use this coupon.")

    if coupon.type == Coupon.Type.PERCENT:
        discount = subtotal * coupon.value / 100
        if coupon.max_discount:
            discount = min(discount, coupon.max_discount)
    else:
        discount = coupon.value
    discount = min(round_half_up(discount), subtotal)
    return CouponResult(True, discount, f"{coupon.code} applied: you save {taka(discount)}.")


def redeem_coupon(*, coupon: Coupon, customer, order) -> None:
    """Called inside the checkout transaction after the order row exists."""
    Coupon.objects.filter(pk=coupon.pk).update(used=F("used") + 1)  # atomic increment, no lost updates
    CouponRedemption.objects.create(coupon=coupon, customer=customer, order=order)


# ---------------------------------------------------------------------------
# Flash sale
# ---------------------------------------------------------------------------
@transaction.atomic
def save_flash_sale(*, data: dict) -> FlashSale:
    sale = FlashSale.load()
    items = data.pop("items", None)
    for field, value in data.items():
        setattr(sale, field, value)
    sale.save()
    if items is not None:
        sale.items.all().delete()
        FlashSaleItem.objects.bulk_create(
            [
                FlashSaleItem(flash_sale=sale, product=item["product"], price=item["price"], position=i)
                for i, item in enumerate(items)
            ]
        )
    activity.record("marketing", "Flash sale settings updated")
    zcache.bump_after_commit(zcache.CATALOG, zcache.CONTENT)
    return sale


# ---------------------------------------------------------------------------
# Newsletter
# ---------------------------------------------------------------------------
def subscribe(email: str) -> Subscriber:
    email = email.strip().lower()
    if Subscriber.objects.filter(email__iexact=email).exists():
        raise ValidationError({"email": ["You are already subscribed."]}, code="already_subscribed")
    try:
        with transaction.atomic():
            return Subscriber.objects.create(email=email)
    except IntegrityError:  # two submits at the same moment
        raise ValidationError({"email": ["You are already subscribed."]}, code="already_subscribed") from None
