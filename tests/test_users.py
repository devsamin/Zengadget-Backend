import pytest
from django.urls import reverse
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken

from apps.users.models import Customer, Role, User

from .conftest import client_for

pytestmark = pytest.mark.django_db

ME_URL = reverse("users:me")
CUSTOMERS_URL = "/api/v1/admin/customers/"
STAFF_URL = "/api/v1/admin/staff/"


class TestUserModel:
    def test_email_is_normalized_and_used_as_username(self):
        user = User.objects.create_user(email="  Mixed.Case@Example.COM ", password="x-Passw0rd-123")
        assert user.email == "mixed.case@example.com"
        assert user.get_username() == "mixed.case@example.com"

    def test_create_superuser_is_an_admin(self):
        admin = User.objects.create_superuser(email="root@example.com", password="x-Passw0rd-123")
        assert admin.is_staff and admin.is_superuser and admin.is_email_verified
        assert admin.role == Role.ADMIN

    def test_django_admin_access_follows_role(self, make_user):
        assert make_user(email="a@example.com", role=Role.ADMIN).is_staff is True
        assert make_user(email="m@example.com", role=Role.MANAGER).is_staff is False
        assert make_user(email="c@example.com").is_staff is False

    def test_email_is_required(self):
        with pytest.raises(ValueError):
            User.objects.create_user(email="", password="x")


class TestProfile:
    def test_get_own_profile(self, auth_client, user):
        body = auth_client.get(ME_URL).json()
        assert body["email"] == user.email
        assert body["name"] == "Jane Doe"
        assert body["phone"] == "01711111111"
        assert body["role"] == "customer"
        assert body["customerId"] == str(user.customer.id)
        assert "password" not in body

    def test_update_profile_fields(self, auth_client, user):
        response = auth_client.patch(
            ME_URL, {"name": "Janet Doe", "city": "Sylhet", "address": "Zindabazar"}, format="json"
        )
        assert response.status_code == 200
        assert response.json()["name"] == "Janet Doe"
        user.refresh_from_db()
        user.customer.refresh_from_db()
        assert user.full_name == "Janet Doe"
        assert user.customer.city == "Sylhet"

    def test_mass_assignment_is_ignored(self, auth_client, user):
        response = auth_client.patch(
            ME_URL, {"email": "hacker@example.com", "role": "admin", "isEmailVerified": False}, format="json"
        )
        assert response.status_code == 200
        user.refresh_from_db()
        assert user.email == "user@example.com"
        assert user.role == Role.CUSTOMER
        assert user.is_email_verified is True

    def test_requires_authentication(self, api_client):
        response = api_client.get(ME_URL)
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "not_authenticated"


class TestAdminCustomers:
    def test_permissions(self, api_client, auth_client, staff_client):
        assert api_client.get(CUSTOMERS_URL).status_code == 401
        assert auth_client.get(CUSTOMERS_URL).status_code == 403
        assert staff_client.get(CUSTOMERS_URL).status_code == 200

    def test_lists_registered_and_guest_customers_with_search(self, staff_client, user):
        Customer.objects.create(name="Guest Buyer", phone="01822222222")
        body = staff_client.get(CUSTOMERS_URL).json()
        assert body["count"] == 2
        guests = staff_client.get(CUSTOMERS_URL, {"guest": "true"}).json()["results"]
        assert [c["name"] for c in guests] == ["Guest Buyer"]
        found = staff_client.get(CUSTOMERS_URL, {"search": "0182222"}).json()["results"]
        assert [c["name"] for c in found] == ["Guest Buyer"]
        assert {"ordersCount", "totalSpent", "lastOrderAt", "isGuest"} <= found[0].keys()

    def test_staff_cannot_block_but_manager_can(self, staff_client, manager_client, api_client, user):
        url = f"{CUSTOMERS_URL}{user.customer.id}/"
        assert staff_client.patch(url, {"status": "blocked"}, format="json").status_code == 403

        refresh = api_client.post(
            "/api/v1/auth/login/", {"identifier": user.email, "password": "Str0ng-Passw0rd!"}
        ).json()["refresh"]
        response = manager_client.patch(url, {"status": "blocked"}, format="json")
        assert response.status_code == 200
        user.refresh_from_db()
        assert user.is_active is False
        assert BlacklistedToken.objects.filter(token__user=user).exists()
        assert api_client.post("/api/v1/auth/token/refresh/", {"refresh": refresh}).status_code == 401

    def test_invalid_page_returns_standard_404(self, staff_client):
        response = staff_client.get(CUSTOMERS_URL, {"page": 99})
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "not_found"


class TestAdminStaff:
    def test_only_admins(self, manager_client, admin_client):
        assert manager_client.get(STAFF_URL).status_code == 403
        assert admin_client.get(STAFF_URL).status_code == 200

    def test_invite_staff_emails_a_set_password_code(
        self, admin_client, mailoutbox, django_capture_on_commit_callbacks
    ):
        with django_capture_on_commit_callbacks(execute=True):
            response = admin_client.post(
                STAFF_URL,
                {"email": "New@Example.com", "name": "New Person", "role": "manager"},
                format="json",
            )
        assert response.status_code == 201, response.json()
        invited = User.objects.get(email="new@example.com")
        assert invited.role == Role.MANAGER
        assert not invited.has_usable_password()
        assert mailoutbox and mailoutbox[-1].to == ["new@example.com"]

    def test_cannot_invite_customer_role(self, admin_client):
        response = admin_client.post(
            STAFF_URL, {"email": "x@example.com", "name": "X", "role": "customer"}, format="json"
        )
        assert response.status_code == 400

    def test_role_change_takes_effect_immediately(self, admin_client, staff_user):
        staff = client_for(staff_user)
        assert staff.get("/api/v1/admin/coupons/").status_code == 403
        admin_client.patch(f"{STAFF_URL}{staff_user.pk}/", {"role": "manager"}, format="json")
        assert staff.get("/api/v1/admin/coupons/").status_code == 200

    def test_admin_cannot_demote_self(self, admin_client, admin_user):
        response = admin_client.patch(f"{STAFF_URL}{admin_user.pk}/", {"role": "staff"}, format="json")
        assert response.status_code == 400

    def test_deactivate_revokes_access(self, admin_client, staff_user):
        staff = client_for(staff_user)
        assert admin_client.delete(f"{STAFF_URL}{staff_user.pk}/").status_code == 204
        assert staff.get("/api/v1/admin/orders/").status_code == 401
