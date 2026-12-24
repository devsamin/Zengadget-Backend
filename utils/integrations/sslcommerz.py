"""
SSLCommerz client (one integration for bKash, Nagad, Rocket, Visa/Mastercard/Amex, net banking).

Flow:
    1. init_session()      server -> SSLCommerz: create a session, get `GatewayPageURL`
    2. the browser goes to GatewayPageURL and the customer pays there
    3. SSLCommerz -> our IPN URL (server to server) with `val_id`, `tran_id`, `status`
    4. validate(val_id)    server -> SSLCommerz: "is this val_id really VALID, for how much?"
    5. only now we mark the order paid (amount, currency and tran_id must match our records)

Endpoints (verify against the official SSLCommerz developer docs before going live):
    sandbox  https://sandbox.sslcommerz.com
    live     https://securepay.sslcommerz.com
"""

import logging
from typing import Any

import requests
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

logger = logging.getLogger(__name__)

SESSION_PATH = "/gwprocess/v4/api.php"
VALIDATION_PATH = "/validator/api/validationserverAPI.php"
QUERY_BY_TRAN_PATH = "/validator/api/merchantTransIDvalidationAPI.php"


class GatewayError(Exception):
    """The gateway could not be reached or rejected the request."""


def base_url() -> str:
    return (
        "https://sandbox.sslcommerz.com"
        if settings.SSLCOMMERZ_SANDBOX
        else "https://securepay.sslcommerz.com"
    )


def _credentials() -> dict[str, str]:
    if not (settings.SSLCOMMERZ_STORE_ID and settings.SSLCOMMERZ_STORE_PASSWORD):
        raise ImproperlyConfigured(
            "Set SSLCOMMERZ_STORE_ID and SSLCOMMERZ_STORE_PASSWORD to take online payments."
        )
    return {"store_id": settings.SSLCOMMERZ_STORE_ID, "store_passwd": settings.SSLCOMMERZ_STORE_PASSWORD}


def _request(method: str, path: str, **kwargs) -> dict[str, Any]:
    try:
        response = requests.request(method, base_url() + path, timeout=settings.SSLCOMMERZ_TIMEOUT, **kwargs)
        response.raise_for_status()
        return response.json()
    except (requests.RequestException, ValueError) as exc:
        # Never log kwargs: they contain the store password.
        logger.warning("SSLCommerz %s failed: %s", path, exc.__class__.__name__)
        raise GatewayError("Payment gateway is not reachable. Please try again.") from exc


def init_session(*, tran_id: str, amount: int, order, callback_base: str) -> dict[str, Any]:
    data = {
        **_credentials(),
        "total_amount": f"{amount:.2f}",
        "currency": "BDT",
        "tran_id": tran_id,
        "success_url": f"{callback_base}/success/",
        "fail_url": f"{callback_base}/fail/",
        "cancel_url": f"{callback_base}/cancel/",
        "ipn_url": f"{callback_base}/ipn/",
        "cus_name": order.ship_name,
        "cus_email": order.ship_email or "customer@zengadget.invalid",
        "cus_add1": order.ship_address,
        "cus_city": order.ship_city,
        "cus_country": "Bangladesh",
        "cus_phone": order.ship_phone,
        "shipping_method": "NO",
        "num_of_item": sum(i.qty for i in order.items.all()),
        "product_name": ", ".join(i.name for i in order.items.all())[:250] or "Gadgets",
        "product_category": "Electronics",
        "product_profile": "general",
        "value_a": order.number,  # echoed back to us; handy for support
    }
    payload = _request("POST", SESSION_PATH, data=data)
    if payload.get("status") != "SUCCESS" or not payload.get("GatewayPageURL"):
        logger.warning("SSLCommerz session refused: %s", payload.get("failedreason", "unknown reason"))
        raise GatewayError(payload.get("failedreason") or "The payment gateway refused the request.")
    return payload


def validate(val_id: str) -> dict[str, Any]:
    params = {**_credentials(), "val_id": val_id, "format": "json", "v": 1}
    return _request("GET", VALIDATION_PATH, params=params)


def query_by_tran_id(tran_id: str) -> dict[str, Any]:
    params = {**_credentials(), "tran_id": tran_id, "format": "json"}
    return _request("GET", QUERY_BY_TRAN_PATH, params=params)
