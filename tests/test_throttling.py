import pytest
from django.urls import reverse

pytestmark = pytest.mark.django_db


def test_login_is_throttled(api_client, user):
    url = reverse("users:login")
    for _ in range(5):  # auth_login rate in test settings: 5/min
        response = api_client.post(url, {"identifier": user.email, "password": "wrong"})
        assert response.status_code == 401

    response = api_client.post(url, {"identifier": user.email, "password": "wrong"})

    assert response.status_code == 429
    error = response.json()["error"]
    assert error["code"] == "throttled"
    assert error["details"]["retryAfter"] > 0
    assert "Retry-After" in response


def test_otp_endpoints_share_a_throttle_scope(api_client):
    forgot = reverse("users:password-forgot")
    verify = reverse("users:email-verify")
    for _ in range(5):
        api_client.post(forgot, {"email": "ghost@example.com"})
        api_client.post(verify, {"email": "ghost@example.com", "otp": "123456"})

    # auth_otp rate in test settings: 10/hour across these endpoints.
    assert api_client.post(forgot, {"email": "ghost@example.com"}).status_code == 429
