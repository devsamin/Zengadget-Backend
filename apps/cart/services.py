"""
Cart logic (port of Frontend/lib/cart.ts + services/session-service.ts).

The browser only ever sends "product X, variant Y, quantity N". Prices, discounts, delivery
and totals are ALWAYS recalculated here from the database, so a modified request can never
change what the customer pays.
"""

import uuid
from dataclasses import dataclass, field

from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone
from rest_framework.exceptions import NotFound, ValidationError

from apps.catalog.models import Product, ProductVariant
from apps.catalog.pricing import with_pricing
from apps.catalog.selectors import visible_category_ids
from apps.content.selectors import get_store_settings
from apps.marketing.services import CouponResult, evaluate_coupon, find_coupon

from .models import Cart, CartItem

MAX_LINE_QTY = 99


# ---------------------------------------------------------------------------
# Finding the cart
# ---------------------------------------------------------------------------
def parse_token(value: str | None) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


def get_cart(*, user_id, token: str | None, create: bool = False) -> Cart | None:
    """
    Signed-in: the user's own cart. Guest: the cart whose id is the X-Cart-Token header.
    A token is never accepted for a cart that belongs to an account.
    """
    if user_id:
        cart = Cart.objects.filter(user_id=user_id).first()
        if cart is None and create:
            try:
                with transaction.atomic():
                    cart = Cart.objects.create(user_id=user_id)
            except IntegrityError:  # created by a parallel request
                cart = Cart.objects.get(user_id=user_id)
        return cart
    cart_id = parse_token(token)
    cart = Cart.objects.filter(pk=cart_id, user__isnull=True).first() if cart_id else None
    if cart is None and create:
        cart = Cart.objects.create()
    return cart


# ---------------------------------------------------------------------------
# Resolving lines and totals
# ---------------------------------------------------------------------------
@dataclass
class Line:
    item: CartItem
    product: Product
    unit_price: int
    unit_compare_at: int | None
    available: int

    @property
    def line_total(self) -> int:
        return self.unit_price * self.item.qty


@dataclass
class CartView:
    cart: Cart | None
    lines: list[Line] = field(default_factory=list)
    subtotal: int = 0
    discount: int = 0
    delivery: int = 0
    total: int = 0
    coupon: CouponResult | None = None
    until_free_delivery: int = 0
    item_count: int = 0
    area: str = "inside"


def storefront_products_by_id(product_ids) -> dict[int, Product]:
    qs = (
        Product.objects.select_related("brand", "category")
        .filter(
            pk__in=product_ids,
            status=Product.Status.ACTIVE,
            brand__active=True,
            category_id__in=visible_category_ids(),
        )
        # One query for all lines instead of asking "does it have variants?" per line (N+1).
        .annotate(has_variants=Exists(ProductVariant.objects.filter(product_id=OuterRef("pk"))))
    )
    return {p.pk: p for p in with_pricing(qs)}


def resolve_lines(items: list[CartItem]) -> list[Line]:
    """Drop lines whose product disappeared or whose variant no longer exists (frontend resolveCart)."""
    products = storefront_products_by_id({i.product_id for i in items})
    lines = []
    for item in items:
        product = products.get(item.product_id)
        if product is None:
            continue
        variant = item.variant
        if variant is None and product.has_variants:
            continue
        delta = variant.price_delta if variant else 0
        compare = product.regular_price if product.price < product.regular_price else None
        lines.append(
            Line(
                item=item,
                product=product,
                unit_price=max(0, product.price + delta),
                unit_compare_at=(compare + delta) if compare else None,
                available=variant.stock if variant else product.stock,
            )
        )
    return lines


def calculate(lines: list[Line], *, coupon_code: str, area: str, customer=None) -> dict:
    """Port of `cartTotals`."""
    settings_row = get_store_settings()
    subtotal = sum(line.line_total for line in lines)
    coupon_result = None
    if coupon_code:
        coupon_result = evaluate_coupon(find_coupon(coupon_code), subtotal, customer=customer)
    discount = coupon_result.discount if coupon_result and coupon_result.ok else 0
    threshold = settings_row.free_delivery_threshold
    free = threshold > 0 and subtotal >= threshold
    if not lines or free:
        delivery = 0
    else:
        delivery = settings_row.delivery_inside if area == "inside" else settings_row.delivery_outside
    return {
        "subtotal": subtotal,
        "discount": discount,
        "delivery": delivery,
        "total": subtotal - discount + delivery,
        "coupon": coupon_result,
        "until_free_delivery": 0 if free or threshold <= 0 else max(0, threshold - subtotal),
        "item_count": sum(line.item.qty for line in lines),
    }


def view_cart(
    cart: Cart | None, *, area: str = "inside", customer=None, item_ids: list[int] | None = None
) -> CartView:
    """With `item_ids`, the cart as if it held only those lines (the ones being bought now)."""
    if cart is None:
        return CartView(
            cart=None, area=area, **{k: v for k, v in calculate([], coupon_code="", area=area).items()}
        )
    items = list(CartItem.objects.filter(cart=cart).select_related("variant"))
    lines = resolve_lines(items)
    if item_ids is not None:
        lines = [line for line in lines if line.item.pk in item_ids]
    totals = calculate(lines, coupon_code=cart.coupon_code, area=area, customer=customer)
    return CartView(cart=cart, lines=lines, area=area, **totals)


# ---------------------------------------------------------------------------
# Changing the cart
# ---------------------------------------------------------------------------
def _touch(cart: Cart) -> None:
    cart.reminder_sent_at = None  # activity re-arms the abandoned-cart reminder
    cart.save(update_fields=["updated_at", "reminder_sent_at"])


def _stock_for(product: Product, variant_id) -> tuple[int, object]:
    if variant_id:
        variant = product.variants.filter(pk=variant_id).first()
        if variant is None:
            raise ValidationError({"variant_id": ["This option is not available for the product."]})
        return variant.stock, variant
    if product.variants.exists():
        raise ValidationError({"variant_id": ["Choose an option first."]})
    return product.stock, None


@transaction.atomic
def add_item(cart: Cart, *, product_id: int, variant_id: int | None = None, qty: int = 1) -> None:
    product = storefront_products_by_id([product_id]).get(product_id)
    if product is None:
        raise NotFound("Product not found.")
    stock, variant = _stock_for(product, variant_id)
    if stock <= 0:
        raise ValidationError({"qty": ["This item is out of stock."]}, code="out_of_stock")
    item = CartItem.objects.select_for_update().filter(cart=cart, product=product, variant=variant).first()
    current = item.qty if item else 0
    if current >= stock:
        raise ValidationError(
            {"qty": [f"You already have all {stock} available in your cart."]}, code="out_of_stock"
        )
    new_qty = min(stock, current + qty, MAX_LINE_QTY)
    if item:
        item.qty = new_qty
        item.save(update_fields=["qty"])
    else:
        CartItem.objects.create(cart=cart, product=product, variant=variant, qty=new_qty)
    _touch(cart)


@transaction.atomic
def set_quantity(cart: Cart, *, item_id: int, qty: int) -> None:
    item = (
        # Lock the line only: PostgreSQL cannot lock the nullable variant side of the join.
        CartItem.objects.select_for_update(of=("self",))
        .select_related("product", "variant")
        .filter(cart=cart, pk=item_id)
        .first()
    )
    if item is None:
        raise NotFound("Cart line not found.")
    stock = item.variant.stock if item.variant else item.product.stock
    item.qty = max(1, min(qty, max(1, stock), MAX_LINE_QTY))
    item.save(update_fields=["qty"])
    _touch(cart)


@transaction.atomic
def remove_item(cart: Cart, *, item_id: int) -> None:
    deleted, _ = CartItem.objects.filter(cart=cart, pk=item_id).delete()
    if not deleted:
        raise NotFound("Cart line not found.")
    _touch(cart)


@transaction.atomic
def clear(cart: Cart) -> None:
    cart.items.all().delete()
    cart.coupon_code = ""
    cart.save(update_fields=["coupon_code", "updated_at"])


def apply_coupon(cart: Cart, *, code: str, customer=None, item_ids: list[int] | None = None) -> CouponResult:
    """With `item_ids`, the minimum spend is checked against those lines only."""
    code = code.strip().upper()
    subtotal = view_cart(cart, item_ids=item_ids).subtotal
    result = evaluate_coupon(find_coupon(code), subtotal, customer=customer)
    if not result.ok:
        raise ValidationError({"code": [result.message]}, code="invalid_coupon")
    cart.coupon_code = code
    cart.save(update_fields=["coupon_code", "updated_at"])
    return result


def remove_coupon(cart: Cart) -> None:
    cart.coupon_code = ""
    cart.save(update_fields=["coupon_code", "updated_at"])


@transaction.atomic
def merge_guest_cart(*, user_id, token: str | None) -> Cart:
    """After login: move the guest cart's lines into the account cart (quantities capped at stock)."""
    user_cart = get_cart(user_id=user_id, token=None, create=True)
    guest_id = parse_token(token)
    guest = (
        Cart.objects.select_for_update().filter(pk=guest_id, user__isnull=True).first() if guest_id else None
    )
    if guest is None:
        return user_cart
    for guest_item in guest.items.select_related("product", "variant"):
        stock = guest_item.variant.stock if guest_item.variant else guest_item.product.stock
        if stock <= 0:
            continue
        item, created = CartItem.objects.get_or_create(
            cart=user_cart,
            product=guest_item.product,
            variant=guest_item.variant,
            defaults={"qty": min(guest_item.qty, stock)},
        )
        if not created:
            item.qty = min(item.qty + guest_item.qty, stock, MAX_LINE_QTY)
            item.save(update_fields=["qty"])
    if guest.coupon_code and not user_cart.coupon_code:
        user_cart.coupon_code = guest.coupon_code
    guest.delete()
    user_cart.updated_at = timezone.now()
    user_cart.save(update_fields=["coupon_code", "updated_at"])
    return user_cart
