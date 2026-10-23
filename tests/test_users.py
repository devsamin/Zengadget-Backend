import pytest
from django.urls import reverse

from apps.users.models import User

pytestmark = pytest.mark.django_db

ME_URL = reverse("users:me")
USER_LIST_URL = reverse("users:user-list")


class TestUserModel:
    def test_email_is_normalized_and_used_as_username(self):
        user = User.objects.create_user(email="  Mixed.Case@Example.COM ", password="x-Passw0rd-123")
        assert user.email == "mixed.case@example.com"
        assert user.get_username() == "mixed.case@example.com"
        assert not hasattr(user, "username") or user.username is None

    def test_create_superuser_sets_flags(self):
        admin = User.objects.create_superuser(email="root@example.com", password="x-Passw0rd-123")
        assert admin.is_staff and admin.is_superuser and admin.is_email_verified

    def test_email_is_required(self):
        with pytest.raises(ValueError):
            User.objects.create_user(email="", password="x")


class TestProfile:
    def test_get_own_profile(self, auth_client, user):
        response = auth_client.get(ME_URL)
        assert response.status_code == 200
        assert response.json() == {
            "id": str(user.id),
            "email": user.email,
            "first_name": "Jane",
            "last_name": "Doe",
            "is_email_verified": True,
            "date_joined": response.json()["date_joined"],
        }

    def test_update_profile(self, auth_client, user):
        response = auth_client.patch(ME_URL, {"first_name": "Janet"})
        assert response.status_code == 200
        user.refresh_from_db()
        assert user.first_name == "Janet"

    def test_read_only_fields_cannot_be_changed(self, auth_client, user):
        response = auth_client.patch(
            ME_URL, {"email": "hacker@example.com", "is_email_verified": False, "is_staff": True}
        )
        assert response.status_code == 200
        user.refresh_from_db()
        assert user.email == "user@example.com"
        assert user.is_email_verified is True
        assert user.is_staff is False

    def test_requires_authentication(self, api_client):
        response = api_client.get(ME_URL)
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "not_authenticated"


class TestAdminUserList:
    def test_regular_user_is_forbidden(self, auth_client):
        response = auth_client.get(USER_LIST_URL)
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "permission_denied"

    def test_anonymous_is_unauthorized(self, api_client):
        assert api_client.get(USER_LIST_URL).status_code == 401

    def test_admin_gets_paginated_list(self, admin_client, make_user):
        for i in range(3):
            make_user(email=f"u{i}@example.com")
        response = admin_client.get(USER_LIST_URL, {"page_size": 2})
        assert response.status_code == 200
        body = response.json()
        assert body["count"] == 4  # 3 users + admin
        assert body["total_pages"] == 2
        assert body["page"] == 1
        assert len(body["results"]) == 2
        assert body["next"] is not None

    def test_admin_can_filter_search_and_order(self, admin_client, make_user):
        make_user(email="alice@example.com", first_name="Alice")
        make_user(email="bob@example.com", is_email_verified=False)

        unverified = admin_client.get(USER_LIST_URL, {"is_email_verified": "false"}).json()
        assert [u["email"] for u in unverified["results"]] == ["bob@example.com"]

        search = admin_client.get(USER_LIST_URL, {"search": "alice"}).json()
        assert [u["email"] for u in search["results"]] == ["alice@example.com"]

        ordered = admin_client.get(USER_LIST_URL, {"ordering": "email"}).json()
        emails = [u["email"] for u in ordered["results"]]
        assert emails == sorted(emails)

    def test_invalid_page_returns_standard_404(self, admin_client):
        response = admin_client.get(USER_LIST_URL, {"page": 99})
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "not_found"
