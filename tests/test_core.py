import json
from datetime import timedelta
from unittest import mock

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.utils import timezone

from apps.core.tasks import send_email
from apps.users.models import OneTimePassword
from apps.users.tasks import purge_expired_otps
from utils.settings_validation import validate_production_settings

STRONG_KEY = "k7Yq-3vR9mZ2pLx8Wn4Tb6Hc1Jd5Fg0Se-Qa7Uy2Io9Pk3Lm6Nb8Vc4Xz1Ar5Ts0"


class TestErrorHandling:
    def test_unknown_url_returns_json_404(self, client):
        response = client.get("/does-not-exist/")
        assert response.status_code == 404
        assert response.json() == {"error": {"code": "not_found", "message": "Not found."}}

    def test_method_not_allowed_uses_standard_format(self, client):
        response = client.get("/api/v1/auth/login/")
        assert response.status_code == 405
        assert response.json()["error"]["code"] == "method_not_allowed"

    @pytest.mark.django_db
    def test_unhandled_exception_returns_generic_500(self, auth_client):
        with mock.patch("apps.users.views.MeView.get_object", side_effect=RuntimeError("db password leak")):
            response = auth_client.get("/api/v1/users/me/")
        assert response.status_code == 500
        assert response.json() == {
            "error": {"code": "server_error", "message": "An unexpected error occurred."}
        }


class TestProductionSettingsValidation:
    def _valid(self, **overrides):
        settings = {
            "DEBUG": False,
            "SECRET_KEY": STRONG_KEY,
            "SIMPLE_JWT": {"SIGNING_KEY": STRONG_KEY},
            "ALLOWED_HOSTS": ["api.example.com"],
            "CORS_ALLOW_ALL_ORIGINS": False,
            "EMAIL_BACKEND": "django.core.mail.backends.smtp.EmailBackend",
        }
        settings.update(overrides)
        return settings

    def test_valid_configuration_passes(self):
        assert validate_production_settings(self._valid()) == []

    @pytest.mark.parametrize(
        "overrides",
        [
            {"DEBUG": True},
            {"SECRET_KEY": "change-me"},
            {"SECRET_KEY": "django-insecure-" + "x" * 60},
            {"SIMPLE_JWT": {"SIGNING_KEY": "short"}},
            {"ALLOWED_HOSTS": []},
            {"ALLOWED_HOSTS": ["*"]},
            {"CORS_ALLOW_ALL_ORIGINS": True},
            {"EMAIL_BACKEND": "django.core.mail.backends.console.EmailBackend"},
        ],
    )
    def test_unsafe_values_are_reported(self, overrides):
        assert len(validate_production_settings(self._valid(**overrides))) == 1

    def test_errors_never_echo_secret_values(self):
        errors = validate_production_settings(self._valid(SECRET_KEY="my-weak-secret"))
        assert errors and all("my-weak-secret" not in e for e in errors)


@pytest.mark.django_db
class TestTasks:
    def test_purge_expired_otps(self, user):
        now = timezone.now()
        OneTimePassword.objects.create(
            user=user, purpose="password_reset", code_hash="x", expires_at=now - timedelta(minutes=1)
        )
        active = OneTimePassword.objects.create(
            user=user, purpose="password_reset", code_hash="y", expires_at=now + timedelta(minutes=5)
        )
        assert purge_expired_otps.delay().get() == 1
        assert list(OneTimePassword.objects.all()) == [active]

    def test_send_email_failure_is_logged_without_body(self, caplog):
        with mock.patch("apps.core.tasks.send_mail", side_effect=OSError("smtp down")):
            send_email.delay(subject="Code", message="Your code is: 123456", recipient_list=["a@b.co"])
        assert "Failed to send email" in caplog.text
        assert "123456" not in caplog.text


def test_openapi_schema_generates_without_warnings(tmp_path):
    output = tmp_path / "schema.yml"
    call_command("spectacular", "--validate", "--fail-on-warn", "--file", str(output))
    schema = output.read_text()
    assert "/api/v1/auth/login/" in schema
    assert "jwtAuth" in schema


class TestOptionalIntegrations:
    def test_payment_gateway_requires_configuration(self, settings):
        from utils.integrations.payments import get_payment_gateway

        settings.PAYMENT_PROVIDER = ""
        with pytest.raises(ImproperlyConfigured):
            get_payment_gateway()

    def test_stripe_webhook_signature_is_verified(self, settings):
        stripe = pytest.importorskip("stripe")
        from utils.integrations.payments import PaymentError, get_payment_gateway

        settings.PAYMENT_PROVIDER = "stripe"
        settings.STRIPE_SECRET_KEY = "sk_test_dummy"
        settings.STRIPE_WEBHOOK_SECRET = "whsec_test"
        gateway = get_payment_gateway()

        payload = json.dumps(
            {"id": "evt_1", "object": "event", "type": "payment_intent.succeeded", "data": {"object": {}}}
        )
        timestamp = int(timezone.now().timestamp())
        signature = stripe.WebhookSignature._compute_signature(f"{timestamp}.{payload}", "whsec_test")
        event = gateway.parse_webhook(payload, f"t={timestamp},v1={signature}")
        assert event["type"] == "payment_intent.succeeded"

        with pytest.raises(PaymentError):
            gateway.parse_webhook(payload, f"t={timestamp},v1=bad")

    def test_cloudinary_requires_credentials(self, settings):
        pytest.importorskip("cloudinary")
        from utils.integrations import cloudinary_media

        cloudinary_media._uploader.cache_clear()
        settings.CLOUDINARY_CLOUD_NAME = ""
        with pytest.raises(ImproperlyConfigured):
            cloudinary_media.upload_file(b"data")
        cloudinary_media._uploader.cache_clear()
