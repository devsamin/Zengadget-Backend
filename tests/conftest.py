import re

import pytest
from django.core.cache import cache
from rest_framework.test import APIClient

from apps.users.models import User
from apps.users.services import issue_tokens

DEFAULT_PASSWORD = "Str0ng-Passw0rd!"


@pytest.fixture(autouse=True)
def _clear_cache():
    # Throttle counters live in the cache; isolate them between tests.
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def api_client() -> APIClient:
    return APIClient()


@pytest.fixture
def make_user(db):
    def _make_user(email="user@example.com", password=DEFAULT_PASSWORD, **extra) -> User:
        extra.setdefault("is_email_verified", True)
        return User.objects.create_user(email=email, password=password, **extra)

    return _make_user


@pytest.fixture
def user(make_user) -> User:
    return make_user(first_name="Jane", last_name="Doe")


@pytest.fixture
def admin_user(make_user) -> User:
    return make_user(email="admin@example.com", is_staff=True, is_superuser=True)


@pytest.fixture
def auth_client(user) -> APIClient:
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {issue_tokens(user)['access']}")
    return client


@pytest.fixture
def admin_client(admin_user) -> APIClient:
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {issue_tokens(admin_user)['access']}")
    return client


def extract_otp(message) -> str:
    """Pull the numeric code out of an OTP email."""
    match = re.search(r"code is: (\d+)", message.body)
    assert match, "No OTP found in email body"
    return match.group(1)
