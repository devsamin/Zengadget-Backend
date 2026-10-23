from unittest import mock

import pytest
from django.urls import reverse


def test_liveness_needs_no_database_or_auth(client):
    response = client.get(reverse("core:health"), HTTP_AUTHORIZATION="Bearer not-a-token")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.django_db
def test_readiness_reports_dependencies(client):
    response = client.get(reverse("core:readiness"))
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "checks": {"database": "ok", "cache": "ok"}}


@pytest.mark.django_db
def test_readiness_returns_503_without_leaking_error_details(client):
    with mock.patch("apps.core.views.connection.cursor", side_effect=Exception("password=secret")):
        response = client.get(reverse("core:readiness"))
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "unavailable"
    assert body["checks"]["database"] == "error"
    assert "secret" not in response.content.decode()


def test_responses_carry_request_id(client):
    response = client.get(reverse("core:health"), HTTP_X_REQUEST_ID="abc-123")
    assert response["X-Request-ID"] == "abc-123"

    response = client.get(reverse("core:health"), HTTP_X_REQUEST_ID="bad id with spaces")
    assert response["X-Request-ID"] != "bad id with spaces"
    assert len(response["X-Request-ID"]) == 32
