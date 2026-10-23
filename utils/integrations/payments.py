"""
Payment gateway integration point (optional).

Code depends on the small `PaymentGateway` protocol, so another provider can be added by
implementing it and registering it in `_GATEWAYS`. Stripe is provided out of the box.

Setup (Stripe):
    pip install -r requirements/optional.txt   # or just `stripe`
    PAYMENT_PROVIDER=stripe
    STRIPE_SECRET_KEY=sk_...           STRIPE_WEBHOOK_SECRET=whsec_...

Usage:
    gateway = get_payment_gateway()
    intent = gateway.create_payment_intent(amount=1999, currency="usd", metadata={"order_id": "42"})
    # in a webhook view (use request.body, not parsed data):
    event = gateway.parse_webhook(request.body, request.headers.get("Stripe-Signature", ""))
"""

from typing import Any, Protocol

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured


class PaymentError(Exception):
    """Raised when a gateway call fails or a webhook cannot be verified."""


class PaymentGateway(Protocol):
    def create_payment_intent(
        self,
        *,
        amount: int,
        currency: str,
        metadata: dict[str, str] | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]: ...

    def parse_webhook(self, payload: bytes, signature: str) -> dict[str, Any]: ...


class StripeGateway:
    def __init__(self, *, secret_key: str, webhook_secret: str = ""):
        try:
            import stripe
        except ImportError as exc:
            raise ImproperlyConfigured(
                "Stripe support requires the 'stripe' package (requirements/optional.txt)."
            ) from exc
        if not secret_key:
            raise ImproperlyConfigured("Set STRIPE_SECRET_KEY to use the Stripe gateway.")
        self._stripe = stripe
        self._client = stripe.StripeClient(secret_key)
        self._webhook_secret = webhook_secret

    def create_payment_intent(self, *, amount, currency, metadata=None, idempotency_key=None):
        """`amount` is in the currency's smallest unit (e.g. cents)."""
        options = {"idempotency_key": idempotency_key} if idempotency_key else None
        try:
            intent = self._client.v1.payment_intents.create(
                params={
                    "amount": amount,
                    "currency": currency,
                    "metadata": metadata or {},
                    "automatic_payment_methods": {"enabled": True},
                },
                options=options,
            )
        except self._stripe.StripeError as exc:
            raise PaymentError(exc.user_message or "Payment provider error.") from exc
        return {"id": intent.id, "client_secret": intent.client_secret, "status": intent.status}

    def parse_webhook(self, payload, signature):
        if not self._webhook_secret:
            raise ImproperlyConfigured("Set STRIPE_WEBHOOK_SECRET to verify Stripe webhooks.")
        try:
            event = self._client.construct_event(payload, signature, self._webhook_secret)
        except (ValueError, self._stripe.SignatureVerificationError) as exc:
            raise PaymentError("Invalid webhook payload or signature.") from exc
        return event.to_dict()


def _stripe_gateway() -> PaymentGateway:
    return StripeGateway(secret_key=settings.STRIPE_SECRET_KEY, webhook_secret=settings.STRIPE_WEBHOOK_SECRET)


_GATEWAYS = {"stripe": _stripe_gateway}


def get_payment_gateway() -> PaymentGateway:
    provider = settings.PAYMENT_PROVIDER.lower()
    if provider not in _GATEWAYS:
        raise ImproperlyConfigured(f"PAYMENT_PROVIDER must be one of: {', '.join(sorted(_GATEWAYS))}.")
    return _GATEWAYS[provider]()
