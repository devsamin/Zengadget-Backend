"""SSLCommerz flow with the gateway mocked. The rules under test:

* an order is marked paid only after OUR call to the validation API agrees on status, tran_id,
  amount and currency, never because of a redirect or a forged IPN body;
* repeated IPNs / success redirects are idempotent.
"""

from unittest import mock

import pytest

from apps.orders.models import Order
from apps.payments.models import Payment
from utils.integrations.sslcommerz import GatewayError

from .conftest import SHIPPING, add_to_cart, checkout

pytestmark = pytest.mark.django_db

GATEWAY_URL = "https://sandbox.sslcommerz.com/gwprocess/v4/gw.php?Q=pay&SESSIONKEY=abc"


@pytest.fixture
def gateway():
    with (
        mock.patch("utils.integrations.sslcommerz.init_session") as init,
        mock.patch("utils.integrations.sslcommerz.validate") as validate,
        mock.patch("utils.integrations.sslcommerz.query_by_tran_id") as query,
    ):
        init.return_value = {"status": "SUCCESS", "GatewayPageURL": GATEWAY_URL, "sessionkey": "abc"}
        query.return_value = {"element": []}
        yield type("Gateway", (), {"init": init, "validate": validate, "query": query})


@pytest.fixture
def online_order(api_client, store, gateway):
    response = checkout(api_client, add_to_cart(api_client, store.bank), method="bkash")
    assert response.status_code == 201, response.json()
    body = response.json()
    assert body["payment"] == {"status": "redirect", "redirectUrl": GATEWAY_URL, "message": ""}
    payment = Payment.objects.get(order__number=body["order"]["id"])
    return payment


def valid_result(payment, **overrides):
    return {
        "status": "VALID",
        "tran_id": payment.tran_id,
        "val_id": "VAL123",
        "amount": f"{payment.amount}.00",
        "currency": "BDT",
        "card_type": "BKASH-BKash",
        "bank_tran_id": "BANK1",
        "risk_level": "0",
        **overrides,
    }


def gateway_post(api_client, path, data):
    """SSLCommerz sends application/x-www-form-urlencoded, like a browser form."""
    from urllib.parse import urlencode

    return api_client.post(
        f"/api/v1/payments/sslcommerz/{path}/",
        urlencode(data),
        content_type="application/x-www-form-urlencoded",
    )


def ipn(api_client, payment, val_id="VAL123"):
    return gateway_post(api_client, "ipn", {"tran_id": payment.tran_id, "val_id": val_id})


def test_checkout_starts_a_gateway_session(online_order, gateway):
    assert online_order.status == Payment.Status.INITIATED
    assert online_order.amount == 4570
    assert gateway.init.call_args.kwargs["tran_id"] == online_order.tran_id
    assert online_order.order.paid is False


def test_valid_ipn_marks_order_paid_once(
    api_client, online_order, gateway, mailoutbox, django_capture_on_commit_callbacks
):
    gateway.validate.return_value = valid_result(online_order)
    with django_capture_on_commit_callbacks(execute=True):
        assert ipn(api_client, online_order).status_code == 200
        assert ipn(api_client, online_order).status_code == 200  # duplicate IPN

    online_order.refresh_from_db()
    order = Order.objects.get(pk=online_order.order_id)
    assert online_order.status == Payment.Status.PAID
    assert (order.paid, order.status) == (True, "Pending")  # staff still confirm by phone
    assert order.events.filter(note__startswith="Payment received").count() == 1
    paid_emails = [m for m in mailoutbox if "paid" in m.subject.lower() or "confirmed" in m.subject.lower()]
    assert len(paid_emails) <= 1


@pytest.mark.parametrize(
    "overrides",
    [
        {"amount": "10.00"},
        {"currency": "USD"},
        {"tran_id": "SOMEONE-ELSE"},
        {"status": "INVALID_TRANSACTION"},
    ],
)
def test_mismatching_validation_is_not_accepted(api_client, online_order, gateway, overrides):
    gateway.validate.return_value = valid_result(online_order, **overrides)
    ipn(api_client, online_order)
    online_order.refresh_from_db()
    assert online_order.status != Payment.Status.PAID
    assert Order.objects.get(pk=online_order.order_id).paid is False


def test_success_redirect_validates_itself_and_redirects(api_client, online_order, gateway, settings):
    gateway.validate.return_value = valid_result(online_order)
    response = gateway_post(api_client, "success", {"tran_id": online_order.tran_id, "val_id": "VAL123"})
    assert response.status_code == 303
    assert response["Location"].startswith(f"{settings.FRONTEND_URL}/checkout/success?")
    assert "payment=paid" in response["Location"]
    gateway.validate.assert_called_once_with("VAL123")


def test_success_redirect_without_valid_gateway_answer_is_not_paid(api_client, online_order, gateway):
    gateway.validate.side_effect = GatewayError("timeout")
    response = gateway_post(api_client, "success", {"tran_id": online_order.tran_id, "val_id": "FORGED"})
    assert response.status_code == 303
    assert "payment=pending" in response["Location"]
    assert Order.objects.get(pk=online_order.order_id).paid is False


def test_ipn_asks_for_retry_when_gateway_is_down(api_client, online_order, gateway):
    gateway.validate.side_effect = GatewayError("down")
    assert ipn(api_client, online_order).status_code == 503


def test_fail_and_cancel_never_touch_a_paid_payment(api_client, online_order, gateway):
    gateway.validate.return_value = valid_result(online_order)
    ipn(api_client, online_order)
    gateway_post(api_client, "fail", {"tran_id": online_order.tran_id})
    online_order.refresh_from_db()
    assert online_order.status == Payment.Status.PAID


def test_fail_closes_an_open_payment(api_client, online_order):
    response = gateway_post(api_client, "fail", {"tran_id": online_order.tran_id})
    assert response.status_code == 303 and "payment=failed" in response["Location"]
    online_order.refresh_from_db()
    assert online_order.status == Payment.Status.FAILED


def test_late_payment_on_cancelled_order_is_flagged_for_refund(
    api_client, staff_client, online_order, gateway
):
    staff_client.post(
        f"/api/v1/admin/orders/{online_order.order.number}/status/", {"status": "Cancelled"}, format="json"
    )
    gateway.validate.return_value = valid_result(online_order)
    ipn(api_client, online_order)
    online_order.refresh_from_db()
    assert online_order.status == Payment.Status.REFUND_PENDING
    assert Order.objects.get(pk=online_order.order_id).paid is False


def test_retry_payment_requires_owner_or_phone(api_client, online_order, gateway):
    url = "/api/v1/payments/sslcommerz/init/"
    number = online_order.order.number
    assert api_client.post(url, {"orderNumber": number}, format="json").status_code == 403
    response = api_client.post(url, {"orderNumber": number, "phone": SHIPPING["phone"]}, format="json")
    assert response.status_code == 200
    assert response.json()["redirectUrl"] == GATEWAY_URL


def test_unpaid_online_orders_are_cancelled_and_restocked(online_order, gateway, settings, store):
    from datetime import timedelta

    from django.utils import timezone

    from apps.orders.tasks import cancel_unpaid_online_orders

    Order.objects.filter(pk=online_order.order_id).update(
        created_at=timezone.now() - timedelta(minutes=settings.PAYMENT_PENDING_EXPIRY_MINUTES + 1)
    )
    cancel_unpaid_online_orders()
    order = Order.objects.get(pk=online_order.order_id)
    assert order.status == "Cancelled"
    store.bank.refresh_from_db()
    assert store.bank.stock == 10
    online_order.refresh_from_db()
    assert online_order.status == Payment.Status.EXPIRED
