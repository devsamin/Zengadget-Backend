import os
import subprocess
import sys
from datetime import timedelta
from unittest import mock

import pytest
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.management import CommandError, call_command
from django.db import connection
from django.utils import timezone

from apps.core.checks import production_services
from apps.core.tasks import send_email
from apps.users.models import OneTimePassword
from apps.users.tasks import purge_expired_otps
from utils.settings_validation import (
    is_remote_host,
    validate_production_database,
    validate_production_settings,
)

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
        with mock.patch("apps.users.views.MeView.get_user", side_effect=RuntimeError("db password leak")):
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
            "FRONTEND_URL": "https://zengadget.example",
            "BACKEND_URL": "https://api.zengadget.example",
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
            {"BACKEND_URL": "http://localhost:8000"},
            {"FRONTEND_URL": ""},
        ],
    )
    def test_unsafe_values_are_reported(self, overrides):
        assert len(validate_production_settings(self._valid(**overrides))) == 1

    def test_errors_never_echo_secret_values(self):
        errors = validate_production_settings(self._valid(SECRET_KEY="my-weak-secret"))
        assert errors and all("my-weak-secret" not in e for e in errors)

    def test_live_payments_need_credentials(self):
        assert validate_production_settings(self._valid(SSLCOMMERZ_SANDBOX=True)) == []
        assert len(validate_production_settings(self._valid(SSLCOMMERZ_SANDBOX=False))) == 1
        live = {"SSLCOMMERZ_STORE_ID": "shop", "SSLCOMMERZ_STORE_PASSWORD": "secret"}
        assert validate_production_settings(self._valid(SSLCOMMERZ_SANDBOX=False, **live)) == []


class TestProductionDatabase:
    NEON = {
        "ENGINE": "django.db.backends.postgresql",
        "HOST": "ep-x-pooler.us-east-2.aws.neon.tech",
        "OPTIONS": {"sslmode": "require"},
    }

    def test_neon_over_tls_passes(self):
        assert validate_production_database(self.NEON, url_is_set=True) == []

    @pytest.mark.parametrize(
        ("change", "url_is_set"),
        [
            ({}, False),
            ({"ENGINE": "django.db.backends.sqlite3"}, True),
            ({"OPTIONS": {"sslmode": "disable"}}, True),
            ({"OPTIONS": {"sslmode": "prefer"}}, True),
        ],
    )
    def test_unsafe_database_is_reported(self, change, url_is_set):
        assert len(validate_production_database({**self.NEON, **change}, url_is_set=url_is_set)) == 1

    @pytest.mark.parametrize(
        ("host", "remote"),
        [
            ("ep-x.us-east-2.aws.neon.tech", True),
            ("db", False),
            ("localhost", False),
            ("127.0.0.1", False),
            ("", False),
            (None, False),
        ],
    )
    def test_remote_host(self, host, remote):
        assert is_remote_host(host) is remote


def _load_settings(module: str, **environ) -> subprocess.CompletedProcess:
    """Import a settings module in a fresh process that sees only these variables."""
    code = (
        "from django.conf import settings as s; d = s.DATABASES['default'];"
        "print(d['HOST'], d['OPTIONS'].get('sslmode'), s.IS_PRODUCTION, s.DEBUG)"
    )
    env = {"PATH": os.environ["PATH"], "DJANGO_SETTINGS_MODULE": f"config.settings.{module}", **environ}
    return subprocess.run(  # noqa: S603
        [sys.executable, "-c", code],
        env=env,
        cwd=settings.BASE_DIR,
        capture_output=True,
        text=True,
        timeout=60,
    )


class TestSettingsModules:
    PRODUCTION = {
        "DJANGO_SECRET_KEY": STRONG_KEY,
        "DJANGO_ALLOWED_HOSTS": "api.example.com",
        "EMAIL_URL": "smtp://mail.example.com:587",
        "FRONTEND_URL": "https://shop.example.com",
        "BACKEND_URL": "https://api.example.com",
    }
    NEON_URL = "postgresql://u:top-secret-pw@ep-x-pooler.us-east-2.aws.neon.tech/db"

    def test_production_reads_database_url_and_defaults_to_tls(self):
        result = _load_settings("production", DATABASE_URL=self.NEON_URL, **self.PRODUCTION)
        assert result.stdout.split() == ["ep-x-pooler.us-east-2.aws.neon.tech", "require", "True", "False"]

    def test_production_does_not_start_without_database_url(self):
        result = _load_settings("production", POSTGRES_HOST="somewhere", **self.PRODUCTION)
        assert result.returncode != 0
        assert "DATABASE_URL must be set" in result.stderr

    def test_production_refuses_an_unencrypted_database_without_leaking_it(self):
        url = f"{self.NEON_URL}?sslmode=disable"
        result = _load_settings("production", DATABASE_URL=url, **self.PRODUCTION)
        assert "sslmode=require" in result.stderr
        assert "top-secret-pw" not in result.stderr + result.stdout


class TestSeedDemoGuard:
    def test_never_with_production_settings(self, settings):
        settings.IS_PRODUCTION = True
        with pytest.raises(CommandError, match="production"):
            call_command("seed_demo")

    @pytest.mark.parametrize("extra", [[], ["--reset"], ["--remote-host", "other.neon.tech"]])
    def test_remote_database_needs_its_host_name(self, settings, monkeypatch, extra):
        settings.DEBUG = True
        monkeypatch.setitem(connection.settings_dict, "HOST", "ep-x.us-east-2.aws.neon.tech")
        with pytest.raises(CommandError, match="not on your computer"):
            call_command("seed_demo", *extra)


class TestDeployChecks:
    def test_silent_outside_production(self, settings):
        settings.IS_PRODUCTION = False
        assert production_services(None) == []

    def test_reports_what_is_missing(self, settings):
        settings.IS_PRODUCTION = True
        settings.REDIS_URL = ""
        settings.CORS_ALLOWED_ORIGINS = ["http://localhost:3000"]
        settings.CLOUDINARY_API_SECRET = ""
        settings.DEFAULT_FROM_EMAIL = "ZenGadget <no-reply@example.com>"
        found = {message.id for message in production_services(None)}
        assert found == {f"zengadget.W00{n}" for n in (1, 2, 3, 4, 5, 6, 7, 9)}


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
        with mock.patch("apps.core.tasks.EmailMultiAlternatives.send", side_effect=OSError("smtp down")):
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
    def test_cloudinary_requires_credentials(self, settings):
        pytest.importorskip("cloudinary")
        from utils.integrations import cloudinary_media

        cloudinary_media._uploader.cache_clear()
        settings.CLOUDINARY_CLOUD_NAME = ""
        with pytest.raises(ImproperlyConfigured):
            cloudinary_media._uploader()
        cloudinary_media._uploader.cache_clear()
