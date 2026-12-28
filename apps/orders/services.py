"""
Checkout and the order lifecycle.

Golden rules applied here:
* The client sends WHAT to buy, never HOW MUCH it costs. Prices, coupon, delivery and totals
  are recalculated from the database inside the checkout transaction.
* Stock is reserved by locking the product rows (SELECT ... FOR UPDATE) in the same
  transaction that creates the order: either everything happens or nothing does.
* Emails are queued with transaction.on_commit, so a rolled-back checkout never emails.
"""

import logging

from django.core.cache import cache
from django.db import IntegrityError, connection, transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.cart.models import Cart, CartItem
from apps.cart.services import calculate, resolve_lines
from apps.content.models import StoreSettings
from apps.core import activity
from apps.inventory.services import StockLine, move_stock
from apps.marketing.models import Coupon
from apps.marketing.services import evaluate_coupon, redeem_coupon
from apps.users.exceptions import AccountBlocked
from apps.users.models import Customer, normalise_phone
from utils import cache as zcache
from utils.email import send_templated_email
from utils.exceptions import Conflict

from .models import ONLINE_METHODS, RELEASED_STATUSES, Order, OrderEvent, OrderItem, OrderStatus

logger = logging.getLogger(__name__)

S = OrderStatus
# Which status may follow which. Forward jumps along the flow are allowed (e.g. a COD order
# confirmed and shipped the same day); Cancelled/Returned are final.
ALLOWED_TRANSITIONS = {
    S.PENDING: {S.CONFIRMED, S.PROCESSING, S.SHIPPED, S.DELIVERED, S.CANCELLED},
    S.CONFIRMED: {S.PROCESSING, S.SHIPPED, S.DELIVERED, S.CANCELLED},
    S.PROCESSING: {S.SHIPPED, S.DELIVERED, S.CANCELLED},
    S.SHIPPED: {S.DELIVERED, S.RETURNED},
    S.DELIVERED: {S.RETURNED},
    S.CANCELLED: set(),
    S.RETURNED: set(),
}


def next_order_number() -> str:
    with connection.cursor() as cursor:
        cursor.execute("SELECT nextval('orders_order_number_seq')")
        return f"ZG-{cursor.fetchone()[0]}"


# ---------------------------------------------------------------------------
# Customer for an order
# ---------------------------------------------------------------------------
def resolve_customer(*, user, shipping: dict) -> Customer:
    phone = normalise_phone(shipping["phone"])
    # A blocked person must not get around the block by checking out as a guest.
    if Customer.objects.filter(phone=phone, status=Customer.Status.BLOCKED).exists():
        raise AccountBlocked("This account cannot place orders. Please contact support.")
    if user is not None:
        customer = Customer.objects.filter(user=user).first()
        if customer is None:  # e.g. a staff member shopping for the first time
            customer = Customer.objects.create(
                user=user,
                name=shipping["name"],
                email=user.email,
                phone=phone,
                city=shipping["city"],
                address=shipping["address"],
            )
    else:
        try:
            with transaction.atomic():
                customer, _ = Customer.objects.get_or_create(
                    phone=phone,
                    user=None,
                    defaults={
                        "name": shipping["name"],
                        "email": shipping.get("email", ""),
                        "city": shipping["city"],
                        "address": shipping["address"],
                    },
                )
        except IntegrityError:  # two guest checkouts with a new phone at the same moment
            customer = Customer.objects.get(phone=phone, user=None)
    if customer.status == Customer.Status.BLOCKED:
        raise AccountBlocked("This account cannot place orders. Please contact support.")
    # Fill in blanks from the latest order, but never overwrite what the customer saved.
    changed = []
    for field in ("city", "address"):
        if not getattr(customer, field) and shipping.get(field):
            setattr(customer, field, shipping[field])
            changed.append(field)
    if not customer.email and shipping.get("email"):
        customer.email = shipping["email"]
        changed.append("email")
    if changed:
        customer.save(update_fields=[*changed, "updated_at"])
    return customer


# ---------------------------------------------------------------------------
# Checkout
# ---------------------------------------------------------------------------
def _bought_same_lines(order: Order, cart: Cart | None, item_ids: list[int] | None) -> bool:
    """
    Is this a retry of the request that placed `order`? Ordered lines leave the cart, so a wanted
    line that is still there was not part of it; nor may the number of lines differ.
    """
    waiting = CartItem.objects.filter(cart=cart) if cart else CartItem.objects.none()
    if item_ids is not None:
        if len(set(item_ids)) != order.items.count():
            return False
        waiting = waiting.filter(pk__in=item_ids)
    return not waiting.exists()


def _existing_for_key(key: str, *, user, phone: str, cart: Cart | None, item_ids) -> Order | None:
    order = Order.objects.select_related("customer").filter(idempotency_key=key).first()
    if order is None:
        return None
    same_owner = order.customer.user_id == user.pk if user else order.ship_phone == normalise_phone(phone)
    if not same_owner:
        raise Conflict("This Idempotency-Key was already used for a different order.")
    if not _bought_same_lines(order, cart, item_ids):
        raise Conflict(
            f"Your order {order.number} was already placed with other items. "
            "Check your cart and place a new order for the rest.",
            code="idempotency_key_reused",
        )
    return order


def place_order(
    *,
    user,
    cart: Cart | None,
    shipping: dict,
    payment_method: str,
    idempotency_key: str | None,
    item_ids: list[int] | None = None,
):
    """
    Returns (order, created). `item_ids` orders only those cart lines and leaves the rest in the
    cart for later; without it the whole cart is ordered.
    """
    if idempotency_key:
        existing = _existing_for_key(
            idempotency_key, user=user, phone=shipping["phone"], cart=cart, item_ids=item_ids
        )
        if existing:
            return existing, False
    if cart is None:
        raise ValidationError({"cart": ["Your cart is empty."]}, code="cart_empty")

    # Short Redis lock: a double-click sends two requests within milliseconds; the second one
    # is refused instead of waiting for the row locks and failing later.
    lock_key = f"lock:checkout:{cart.pk}"
    if not cache.add(lock_key, 1, timeout=30):
        raise Conflict("Your order is already being placed. Please wait a moment.")
    try:
        order = _place_order_locked(
            user=user,
            cart=cart,
            shipping=shipping,
            payment_method=payment_method,
            idempotency_key=idempotency_key,
            item_ids=item_ids,
        )
    except IntegrityError:
        # The same Idempotency-Key committed in a parallel request: return that order.
        if idempotency_key:
            existing = _existing_for_key(
                idempotency_key, user=user, phone=shipping["phone"], cart=cart, item_ids=item_ids
            )
            if existing:
                return existing, False
        raise
    finally:
        cache.delete(lock_key)
    return order, True


@transaction.atomic
def _place_order_locked(*, user, cart, shipping, payment_method, idempotency_key, item_ids) -> Order:
    store = StoreSettings.load()  # fresh row: an admin may have just switched a method off
    if not store.payment_enabled(payment_method):
        raise ValidationError({"payment_method": ["That payment method is not available right now."]})

    items = list(CartItem.objects.filter(cart=cart).select_related("variant"))
    if not items:
        raise ValidationError({"cart": ["Your cart is empty."]}, code="cart_empty")
    wanted = len(items)
    if item_ids is not None:
        wanted = len(set(item_ids))
        items = [item for item in items if item.pk in item_ids]
    lines = resolve_lines(items)
    if len(lines) != wanted:
        raise ValidationError(
            {"cart": ["Some items in your cart are no longer available. Please review your cart."]},
            code="cart_changed",
        )

    customer = resolve_customer(user=user, shipping=shipping)

    coupon = None
    if cart.coupon_code:
        # Lock the coupon row so its usage limit cannot be exceeded by parallel checkouts.
        coupon = Coupon.objects.select_for_update().filter(code=cart.coupon_code).first()
        subtotal = sum(line.line_total for line in lines)
        result = evaluate_coupon(coupon, subtotal, customer=customer)
        if not result.ok:
            raise ValidationError({"coupon": [result.message]}, code="coupon_invalid")
    totals = calculate(lines, coupon_code=cart.coupon_code, area=shipping["area"], customer=customer)

    number = next_order_number()
    # Reserve stock first: raises OutOfStock (and rolls everything back) if someone was faster.
    move_stock(
        [StockLine(line.item.product_id, line.item.variant_id, line.item.qty) for line in lines],
        direction=-1,
        reason=f"Order {number}",
    )
    order = Order.objects.create(
        number=number,
        customer=customer,
        ship_name=shipping["name"],
        ship_phone=normalise_phone(shipping["phone"]),
        ship_email=shipping.get("email", ""),
        ship_address=shipping["address"],
        ship_city=shipping["city"],
        ship_area=shipping["area"],
        ship_note=shipping.get("note", ""),
        subtotal=totals["subtotal"],
        discount=totals["discount"],
        delivery=totals["delivery"],
        total=totals["total"],
        coupon_code=coupon.code if coupon else "",
        payment_method=payment_method,
        idempotency_key=idempotency_key or None,
    )
    OrderItem.objects.bulk_create(
        [
            OrderItem(
                order=order,
                product_id=line.item.product_id,
                variant_id=line.item.variant_id,
                name=line.product.name,
                image=line.product.images[0] if line.product.images else "",
                variant_name=line.item.variant.name if line.item.variant else "",
                price=line.unit_price,
                cost=line.product.cost_price,
                qty=line.item.qty,
            )
            for line in lines
        ]
    )
    OrderEvent.objects.create(order=order, status=S.PENDING, note="Order placed online")
    if coupon:
        redeem_coupon(coupon=coupon, customer=customer, order=order)

    CartItem.objects.filter(pk__in=[line.item.pk for line in lines]).delete()
    cart.coupon_code = ""
    cart.reminder_sent_at = None  # lines kept for later may be reminded about again
    cart.save(update_fields=["coupon_code", "reminder_sent_at", "updated_at"])

    activity.record("order", f"New order {number} from {order.ship_name}")
    zcache.bump_after_commit(zcache.DASHBOARD)
    _email_customer(order, "placed")
    return order


# ---------------------------------------------------------------------------
# Status changes
# ---------------------------------------------------------------------------
STATUS_NOTES = {
    S.CONFIRMED: "Order confirmed",
    S.PROCESSING: "Packing your order",
    S.SHIPPED: "Handed to the courier",
    S.DELIVERED: "Delivered",
    S.CANCELLED: "Order cancelled",
    S.RETURNED: "Order returned",
}


@transaction.atomic
def set_status(*, order: Order, status: str, note: str = "", actor=None) -> Order:
    order = Order.objects.select_for_update().get(pk=order.pk)
    if order.status == status:
        return order
    if status not in ALLOWED_TRANSITIONS[order.status]:
        raise ValidationError(
            {"status": [f"An order that is {order.status} cannot be marked {status}."]},
            code="invalid_transition",
        )

    if status in RELEASED_STATUSES:
        move_stock(
            [StockLine(i.product_id, i.variant_id, i.qty) for i in order.items.all() if i.product_id],
            direction=+1,
            reason=f"{order.number} {status.lower()}",
            actor=actor,
        )
        if order.paid and order.payment_method in ONLINE_METHODS:
            from apps.payments.services import flag_refund

            flag_refund(order)
    if status == S.DELIVERED and not order.paid:
        order.paid = True  # cash collected by the courier
        order.paid_at = timezone.now()

    order.status = status
    order.save(update_fields=["status", "paid", "paid_at", "updated_at"])
    OrderEvent.objects.create(
        order=order, status=status, note=note or STATUS_NOTES.get(status, ""), actor=actor
    )
    activity.record("order", f"{order.number} moved to {status}")
    zcache.bump_after_commit(zcache.DASHBOARD)
    _email_customer(order, status.lower())
    return order


def cancel_by_customer(*, order: Order, user) -> Order:
    if order.customer.user_id != user.pk:
        raise PermissionDenied()
    if order.status != S.PENDING:
        raise ValidationError(
            {"status": ["This order is already being processed. Please contact support to cancel it."]},
            code="cannot_cancel",
        )
    return set_status(order=order, status=S.CANCELLED, note="Cancelled by customer")


def mark_paid(*, order: Order, note: str) -> None:
    """Called by the payment service inside its transaction once the gateway confirmed payment."""
    if order.paid:
        return
    order.paid = True
    order.paid_at = timezone.now()
    order.save(update_fields=["paid", "paid_at", "updated_at"])
    OrderEvent.objects.create(order=order, status=order.status, note=note)
    activity.record("order", f"Payment received for {order.number}")
    zcache.bump_after_commit(zcache.DASHBOARD)
    _email_customer(order, "paid")


# ---------------------------------------------------------------------------
# Customer emails (queued after commit, deduplicated per order + event)
# ---------------------------------------------------------------------------
# event -> (subject, heading inside the email)
CUSTOMER_EMAILS = {
    "placed": ("We received your order {number}", "Thank you for your order!"),
    "paid": ("Payment received for {number}", "Payment received"),
    "confirmed": ("Your order {number} is confirmed", "Your order is confirmed"),
    "processing": ("We are packing your order {number}", "We are packing your order"),
    "shipped": ("Your order {number} is on its way", "Your order is on its way"),
    "delivered": ("Your order {number} was delivered", "Your order was delivered"),
    "cancelled": ("Your order {number} was cancelled", "Your order was cancelled"),
    "returned": ("Return processed for {number}", "Your return is processed"),
}
PROGRESS = [S.PENDING, S.CONFIRMED, S.PROCESSING, S.SHIPPED, S.DELIVERED]


def _progress(order: Order) -> list[dict]:
    """The steps of the order for the progress bar; empty once it is cancelled or returned."""
    if order.status not in PROGRESS:
        return []
    reached = PROGRESS.index(order.status)
    return [
        {"label": step.label, "done": i <= reached, "next_done": i < reached}
        for i, step in enumerate(PROGRESS)
    ]


def _email_customer(order: Order, event: str) -> None:
    from django.conf import settings

    to = order.ship_email or order.customer.email
    if not to or event not in CUSTOMER_EMAILS:
        return
    subject, heading = CUSTOMER_EMAILS[event]
    send_templated_email(
        subject=subject.format(number=order.number),
        template_name="orders/emails/order_update.txt",
        context={
            "order": order,
            "event": event,
            "heading": heading,
            "progress": _progress(order),
            "items": list(order.items.all()),
            "track_url": f"{settings.FRONTEND_URL}/track-order?order={order.number}",
        },
        to=[to],
        dedupe_key=f"order:{order.number}:{event}",
    )
