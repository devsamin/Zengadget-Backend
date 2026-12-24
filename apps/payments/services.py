"""
Online payments. The one rule that matters:

    NEVER mark an order paid because the browser came back to a "success" URL or because a
    request *says* the payment is valid. Ask SSLCommerz's validation API ourselves and check
    status, amount, currency and tran_id against OUR database.

Every completion path (IPN, success redirect, reconciliation job) calls `confirm()`, which is
idempotent: it locks the payment row and does nothing if it is already PAID. SSLCommerz may
send the IPN several times, and the customer may also hit the success URL; the order is paid
exactly once and the customer gets exactly one email.
"""

import logging
import secrets
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.orders.models import RELEASED_STATUSES, Order
from utils.integrations import sslcommerz

from .models import Payment

logger = logging.getLogger(__name__)

VALID_STATUSES = {"VALID", "VALIDATED"}
SETTLED = {Payment.Status.PAID, Payment.Status.REFUND_PENDING, Payment.Status.REFUNDED}


def new_tran_id(order: Order) -> str:
    return f"{order.number}-{secrets.token_hex(4).upper()}"


def callback_base() -> str:
    return f"{settings.BACKEND_URL}/api/v1/payments/sslcommerz"


def start_payment(order: Order) -> dict:
    """Create a Payment row and an SSLCommerz session. Returns {status, redirectUrl, message}."""
    if order.paid:
        return {"status": "paid", "redirect_url": None, "message": "This order is already paid."}
    payment = Payment.objects.create(
        order=order, tran_id=new_tran_id(order), method=order.payment_method, amount=order.total
    )
    try:
        session = sslcommerz.init_session(
            tran_id=payment.tran_id, amount=payment.amount, order=order, callback_base=callback_base()
        )
    except Exception as exc:
        payment.status = Payment.Status.FAILED
        payment.gateway_response = {"error": str(exc)[:200]}
        payment.save(update_fields=["status", "gateway_response", "updated_at"])
        return {
            "status": "error",
            "redirect_url": None,
            "message": "We could not reach the payment gateway. Your order is saved; you can retry payment.",
        }
    payment.gateway_url = session["GatewayPageURL"]
    payment.session_key = session.get("sessionkey", "")[:100]
    payment.save(update_fields=["gateway_url", "session_key", "updated_at"])
    return {"status": "redirect", "redirect_url": payment.gateway_url, "message": ""}


def _amount_matches(reported, expected: int) -> bool:
    try:
        return Decimal(str(reported)) == Decimal(expected)
    except (InvalidOperation, TypeError):
        return False


def confirm(*, tran_id: str, val_id: str) -> Payment | None:
    """
    Validate with SSLCommerz and, if everything matches, mark the payment and order paid.
    Returns the payment (paid or not) or None if the tran_id is unknown.
    """
    if not Payment.objects.filter(tran_id=tran_id).exists():
        logger.warning("Payment callback for unknown tran_id")
        return None
    # The HTTP call happens BEFORE we take any database lock.
    result = sslcommerz.validate(val_id)

    from apps.orders.services import mark_paid

    with transaction.atomic():
        payment = Payment.objects.select_for_update().select_related("order").get(tran_id=tran_id)
        if payment.status in SETTLED:
            return payment  # duplicate IPN / success redirect: already done
        problems = []
        if result.get("status") not in VALID_STATUSES:
            problems.append(f"status={result.get('status')}")
        if result.get("tran_id") != payment.tran_id:
            problems.append("tran_id mismatch")
        if not _amount_matches(result.get("amount"), payment.amount):
            problems.append("amount mismatch")
        if result.get("currency", "BDT") != "BDT":
            problems.append("currency mismatch")

        payment.gateway_response = {
            k: result.get(k)
            for k in (
                "status",
                "tran_id",
                "val_id",
                "amount",
                "currency",
                "card_type",
                "bank_tran_id",
                "risk_level",
                "risk_title",
            )
        }
        payment.val_id = (val_id or "")[:100]
        if problems:
            logger.warning("Payment %s not accepted: %s", tran_id, ", ".join(problems))
            if result.get("status") in {"FAILED", "CANCELLED", "EXPIRED", "INVALID_TRANSACTION"}:
                payment.status = Payment.Status.FAILED
            payment.save(update_fields=["gateway_response", "val_id", "status", "updated_at"])
            return payment

        payment.status = Payment.Status.PAID
        payment.paid_at = timezone.now()
        payment.bank_tran_id = (result.get("bank_tran_id") or "")[:100]
        payment.card_type = (result.get("card_type") or "")[:60]
        payment.risk_level = str(result.get("risk_level") or "")[:4]
        order = payment.order
        if order.status in RELEASED_STATUSES:
            # Money arrived after the order was cancelled (e.g. very late IPN): refund it.
            payment.status = Payment.Status.REFUND_PENDING
            payment.save()
            from apps.core import activity

            activity.record("order", f"{order.number}: payment arrived after cancellation, refund needed")
            return payment
        payment.save()
        label = payment.card_type or payment.get_status_display()
        mark_paid(order=order, note=f"Payment received online ({label})")
        if payment.risk_level == "1":
            from apps.core import activity

            activity.record(
                "order",
                f"{payment.order.number}: payment flagged as risky by SSLCommerz, review before shipping",
            )
    return payment


def mark_closed(*, tran_id: str, status: str) -> None:
    """Fail/cancel callback: only an INITIATED payment can be closed, never a PAID one."""
    Payment.objects.filter(tran_id=tran_id, status=Payment.Status.INITIATED).update(
        status=status, updated_at=timezone.now()
    )


def refresh_order_payment(order_number: str) -> bool:
    """Ask SSLCommerz about the order's open payments (late IPN). Returns True if now paid."""
    for payment in Payment.objects.filter(order__number=order_number, status=Payment.Status.INITIATED):
        result = sslcommerz.query_by_tran_id(payment.tran_id)
        for element in result.get("element", []) or []:
            if element.get("status") in VALID_STATUSES and element.get("val_id"):
                confirmed = confirm(tran_id=payment.tran_id, val_id=element["val_id"])
                if confirmed and confirmed.status == Payment.Status.PAID:
                    return True
    return Order.objects.filter(number=order_number, paid=True).exists()


def expire_open_payments(order: Order) -> None:
    Payment.objects.filter(order=order, status=Payment.Status.INITIATED).update(
        status=Payment.Status.EXPIRED, updated_at=timezone.now()
    )


def flag_refund(order: Order) -> None:
    """A paid online order was cancelled/returned: finance must refund it (SSLCommerz API or by hand)."""
    Payment.objects.filter(order=order, status=Payment.Status.PAID).update(
        status=Payment.Status.REFUND_PENDING, updated_at=timezone.now()
    )
