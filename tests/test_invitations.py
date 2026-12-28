"""Staff invitations, promoting existing customers, and who may enter Django's /admin site."""

from datetime import timedelta

import pytest
from django.test import Client
from django.utils import timezone

from apps.orders.models import Order
from apps.users.backends import ADMIN_ROLE_PERMISSIONS
from apps.users.models import INVITATION_ROLES, Customer, OneTimePassword, Role, User
from apps.users.services import issue_tokens, register_user

from .conftest import DEFAULT_PASSWORD, client_for, extract_otp

pytestmark = pytest.mark.django_db

STAFF_URL = "/api/v1/admin/staff/"
INVITATIONS_URL = f"{STAFF_URL}invitations/"
ACCEPT_URL = "/api/v1/auth/invite/accept/"
LOGIN_URL = "/api/v1/auth/login/"
NEW_PASSWORD = "Fresh-Team-Pass-47"
BACK_OFFICE_ROLES = ["staff", "manager", "admin"]


@pytest.fixture
def invite(admin_client, django_capture_on_commit_callbacks):
    def _invite(email="new@example.com", role="staff", client=admin_client, **extra):
        with django_capture_on_commit_callbacks(execute=True):
            body = {"email": email, "name": "New Person", "role": role, **extra}
            return client.post(STAFF_URL, body, format="json")

    return _invite


@pytest.fixture
def accept(api_client):
    def _accept(email, code, password=NEW_PASSWORD):
        body = {"email": email, "otp": code, "newPassword": password, "newPasswordConfirm": password}
        return api_client.post(ACCEPT_URL, body, format="json")

    return _accept


def sign_in(api_client, email, password=NEW_PASSWORD):
    return api_client.post(LOGIN_URL, {"identifier": email, "password": password}, format="json")


class TestInvitationEmail:
    @pytest.mark.parametrize("role", BACK_OFFICE_ROLES)
    def test_says_what_it_is(self, invite, mailoutbox, settings, role):
        settings.FRONTEND_URL = "https://shop.example"
        assert invite("new+tag@example.com", role).status_code == 201
        message = mailoutbox[-1]
        html = message.alternatives[0].content
        assert message.subject == "You're invited to join ZenGadget"
        assert message.to == ["new+tag@example.com"]
        for body in (message.body, html):
            assert role.capitalize() in body
            assert "https://shop.example/accept-invite?email=new%2Btag%40example.com" in body
            assert extract_otp(message) in body
            assert "48 hours" in body
            assert "password reset" not in body.lower()
            assert "already have a" not in body
        assert "cid:logo" in html  # the branded layout

    def test_customer_is_told_what_stays_and_what_changes(self, invite, user, mailoutbox):
        invite(user.email, promoteCustomer=True)
        for body in (mailoutbox[-1].body, mailoutbox[-1].alternatives[0].content):
            assert "Your orders, wishlist and details stay as they are" in body

    def test_expiry_follows_the_setting(self, invite, mailoutbox, settings):
        settings.STAFF_INVITE_EXPIRY_HOURS = 1
        invite()
        assert "expires in 1 hour." in mailoutbox[-1].body
        left = OneTimePassword.objects.get().expires_at - timezone.now()
        assert timedelta(minutes=59) < left <= timedelta(hours=1)

    def test_other_code_emails_still_say_minutes(self, api_client, user, mailoutbox):
        from apps.users.services import request_password_reset

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr("django.db.transaction.on_commit", lambda run: run())
            request_password_reset(email=user.email)
        assert mailoutbox[-1].subject == "Your password reset code"
        assert "expires in 10 minutes" in mailoutbox[-1].body


class TestAcceptInvitation:
    @pytest.mark.parametrize("role", BACK_OFFICE_ROLES)
    def test_new_person(self, invite, accept, api_client, mailoutbox, role):
        invite(role=role)
        assert sign_in(api_client, "new@example.com").status_code == 401
        assert accept("new@example.com", extract_otp(mailoutbox[-1])).status_code == 200
        response = sign_in(api_client, "new@example.com")
        assert response.status_code == 200
        assert response.json()["user"]["role"] == role

    def test_code_works_once_and_only_with_the_right_value(self, invite, accept, mailoutbox):
        invite()
        code = extract_otp(mailoutbox[-1])
        wrong = "000000" if code != "000000" else "111111"
        assert accept("new@example.com", wrong).status_code == 400
        assert accept("new@example.com", code).status_code == 200
        assert accept("new@example.com", code).status_code == 400

    def test_five_wrong_guesses_lock_the_code(self, invite, accept, mailoutbox):
        invite()
        code = extract_otp(mailoutbox[-1])
        for _ in range(5):
            accept("new@example.com", "000000" if code != "000000" else "111111")
        assert accept("new@example.com", code).status_code == 400

    def test_expired_code_then_invited_again(self, invite, accept, mailoutbox):
        invite(role="staff")
        old = extract_otp(mailoutbox[-1])
        OneTimePassword.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        assert accept("new@example.com", old).status_code == 400
        assert invite(role="manager").status_code == 202
        assert accept("new@example.com", extract_otp(mailoutbox[-1])).status_code == 200
        assert User.objects.get(email="new@example.com").role == Role.MANAGER

    def test_unknown_email_looks_like_a_wrong_code(self, accept, invite):
        invite()
        unknown, wrong = accept("nobody@example.com", "123456"), accept("new@example.com", "12345x")
        assert unknown.status_code == wrong.status_code == 400
        assert unknown.json()["error"]["details"] == {"otp": ["Invalid or expired code."]}

    def test_password_rules_apply(self, invite, accept, mailoutbox):
        invite()
        assert accept("new@example.com", extract_otp(mailoutbox[-1]), "12345678").status_code == 400

    def test_a_password_reset_code_is_not_an_invitation(self, accept, user, mailoutbox):
        from apps.users.services import send_otp

        send_otp(user, "password_reset")
        assert not OneTimePassword.objects.filter(purpose__in=INVITATION_ROLES).exists()
        assert accept(user.email, "123456").status_code == 400


class TestPromoteCustomer:
    @pytest.fixture
    def order(self, user):
        return Order.objects.create(
            number="ZG-77001",
            customer=user.customer,
            ship_name="Jane",
            ship_phone="01711111111",
            ship_address="House 7, Road 3",
            ship_city="Dhaka",
            ship_area="inside",
            subtotal=100,
            total=170,
            delivery=70,
            payment_method="cod",
        )

    def test_asks_before_inviting_a_customer(self, invite, user, mailoutbox):
        response = invite(user.email.upper())
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "customer_exists"
        assert not mailoutbox and not OneTimePassword.objects.exists()

    def test_nothing_changes_until_accepted(self, invite, user, auth_client, api_client):
        assert invite(user.email, "admin", promoteCustomer=True).status_code == 202
        user.refresh_from_db()
        assert (user.role, user.is_staff, user.full_name) == (Role.CUSTOMER, False, "Jane Doe")
        assert auth_client.get("/api/v1/orders/").status_code == 200
        assert auth_client.get("/api/v1/admin/orders/").status_code == 403
        assert sign_in(api_client, user.email, DEFAULT_PASSWORD).status_code == 200

    @pytest.mark.parametrize("role", BACK_OFFICE_ROLES)
    def test_accepting_keeps_the_account_and_its_data(
        self, invite, accept, api_client, user, order, mailoutbox, role
    ):
        before = Customer.objects.filter(user=user).values().get()
        invite(user.email, role, promoteCustomer=True)
        assert accept(user.email, extract_otp(mailoutbox[-1])).status_code == 200

        promoted = User.objects.get(email=user.email)  # .get(): still exactly one account
        assert (promoted.pk, promoted.role, promoted.is_superuser) == (user.pk, role, False)
        assert Customer.objects.filter(user=user).values().get() == before
        client = client_for(promoted)
        assert [o["id"] for o in client.get("/api/v1/orders/").json()["results"]] == [order.number]
        assert client.get("/api/v1/admin/orders/").status_code == 200
        assert sign_in(api_client, "01711111111").status_code == 200  # phone sign-in still works

    def test_old_password_and_sessions_end(self, invite, accept, api_client, user, mailoutbox):
        """Someone who took over the customer's session or password must not become staff."""
        stolen, tokens = client_for(user), issue_tokens(user)
        invite(user.email, "admin", promoteCustomer=True)
        accept(user.email, extract_otp(mailoutbox[-1]))
        assert stolen.get("/api/v1/admin/staff/").status_code == 401
        assert stolen.get("/api/v1/users/me/").json()["error"]["code"] == "role_changed"
        refreshed = api_client.post("/api/v1/auth/token/refresh/", {"refresh": tokens["refresh"]})
        assert refreshed.status_code == 401
        assert sign_in(api_client, user.email, DEFAULT_PASSWORD).status_code == 401

    def test_registering_someone_elses_email_first_gains_nothing(
        self, invite, accept, api_client, mailoutbox
    ):
        register_user(
            email="boss@example.com", password=DEFAULT_PASSWORD, name="Not Boss", phone="01755555555"
        )
        invite("boss@example.com", "admin", promoteCustomer=True)
        assert sign_in(api_client, "boss@example.com", DEFAULT_PASSWORD).status_code == 403
        accept("boss@example.com", extract_otp(mailoutbox[-1]))
        assert sign_in(api_client, "boss@example.com", DEFAULT_PASSWORD).status_code == 401

    def test_forgot_password_does_not_grant_the_role(self, invite, api_client, user, mailoutbox):
        from apps.users.services import reset_password, send_otp

        invite(user.email, "admin", promoteCustomer=True)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr("django.db.transaction.on_commit", lambda run: run())
            send_otp(user, "password_reset")
        reset_password(email=user.email, code=extract_otp(mailoutbox[-1]), new_password=NEW_PASSWORD)
        user.refresh_from_db()
        assert user.role == Role.CUSTOMER

    def test_new_invitation_replaces_the_old_offer(self, invite, accept, user, mailoutbox):
        invite(user.email, "admin", promoteCustomer=True)
        admin_code = extract_otp(mailoutbox[-1])
        invite(user.email, "staff", promoteCustomer=True)
        staff_code = extract_otp(mailoutbox[-1])
        if admin_code != staff_code:
            assert accept(user.email, admin_code).status_code == 400
        assert accept(user.email, staff_code).status_code == 200
        user.refresh_from_db()
        assert user.role == Role.STAFF

    def test_pending_list_and_cancel(self, admin_client, invite, accept, user, mailoutbox):
        invite("brand.new@example.com")
        invite(user.email, "manager", promoteCustomer=True)
        (pending,) = admin_client.get(INVITATIONS_URL).json()
        assert (pending["email"], pending["role"], pending["name"]) == (user.email, "manager", "Jane Doe")
        assert admin_client.delete(f"{INVITATIONS_URL}{pending['id']}/").status_code == 204
        assert admin_client.get(INVITATIONS_URL).json() == []
        assert accept(user.email, extract_otp(mailoutbox[-1])).status_code == 400
        assert admin_client.delete(f"{INVITATIONS_URL}{pending['id']}/").status_code == 404

    def test_blocked_customer(self, invite, accept, manager_client, user, mailoutbox):
        invite(user.email, promoteCustomer=True)
        url = f"/api/v1/admin/customers/{user.customer.pk}/"
        assert manager_client.patch(url, {"status": "blocked"}, format="json").status_code == 200
        assert accept(user.email, extract_otp(mailoutbox[-1])).status_code == 400
        assert invite(user.email, promoteCustomer=True).status_code == 400

    def test_existing_staff_are_not_invited_twice(self, invite, staff_user):
        response = invite(staff_user.email, "admin", promoteCustomer=True)
        assert response.status_code == 400
        staff_user.refresh_from_db()
        assert staff_user.role == Role.STAFF

    def test_customer_list_shows_the_account_role(self, staff_client, user):
        Customer.objects.create(name="Guest", phone="01822222222")
        rows = {c["name"]: c for c in staff_client.get("/api/v1/admin/customers/").json()["results"]}
        assert (rows["Jane Doe"]["accountRole"], rows["Jane Doe"]["accountEmail"]) == ("customer", user.email)
        assert rows["Guest"]["accountRole"] is None


class TestPrivilegeEscalation:
    @pytest.mark.parametrize("who", ["auth_client", "staff_client", "manager_client"])
    def test_only_admins_invite_list_and_cancel(self, request, invite, user, who):
        invite(user.email, "staff", promoteCustomer=True)
        pending = OneTimePassword.objects.get()
        client = request.getfixturevalue(who)
        body = {"email": user.email, "name": "X", "role": "admin", "promoteCustomer": True}
        assert client.post(STAFF_URL, body, format="json").status_code == 403
        assert client.get(INVITATIONS_URL).status_code == 403
        assert client.delete(f"{INVITATIONS_URL}{pending.pk}/").status_code == 403
        assert OneTimePassword.objects.count() == 1

    def test_guests_cannot_invite(self, api_client):
        body = {"email": "x@example.com", "name": "X", "role": "admin"}
        assert api_client.post(STAFF_URL, body, format="json").status_code == 401

    def test_role_cannot_be_chosen_while_accepting(self, api_client, invite, user, mailoutbox):
        invite(user.email, "staff", promoteCustomer=True)
        body = {
            "email": user.email,
            "otp": extract_otp(mailoutbox[-1]),
            "newPassword": NEW_PASSWORD,
            "newPasswordConfirm": NEW_PASSWORD,
            "role": "admin",
            "isSuperuser": True,
        }
        assert api_client.post(ACCEPT_URL, body, format="json").status_code == 200
        user.refresh_from_db()
        assert (user.role, user.is_superuser) == (Role.STAFF, False)

    def test_manager_cannot_switch_off_a_colleague_as_a_customer(self, manager_client, make_user):
        boss = make_user(email="boss@example.com", role=Role.ADMIN, phone="01766666666")
        url = f"/api/v1/admin/customers/{boss.customer.pk}/"
        assert manager_client.patch(url, {"status": "blocked"}, format="json").status_code == 400
        boss.refresh_from_db()
        assert boss.is_active

    def test_demoted_superuser_loses_django_admin(self, make_user, admin_user):
        other = make_user(email="second@example.com", role=Role.ADMIN)
        response = client_for(other).patch(f"{STAFF_URL}{admin_user.pk}/", {"role": "staff"}, format="json")
        assert response.status_code == 200
        admin_user.refresh_from_db()
        assert (admin_user.is_superuser, admin_user.is_staff) == (False, False)


class TestDjangoAdmin:
    @pytest.fixture
    def role_admin(self, make_user) -> User:
        return make_user(email="invited@example.com", role=Role.ADMIN)

    def _client(self, user) -> Client:
        client = Client()
        client.force_login(user, backend="django.contrib.auth.backends.ModelBackend")
        return client

    def test_admin_role_sees_accounts_read_only(self, role_admin, user):
        client = self._client(role_admin)
        index = client.get("/admin/").content.decode()
        assert "permission to view or edit anything" not in index
        assert "/admin/users/customer/" in index and "/admin/users/user/" in index
        for path in (
            "users/user/",
            "users/customer/",
            "users/onetimepassword/",
            f"users/user/{user.pk}/change/",
        ):
            assert client.get(f"/admin/{path}").status_code == 200, path
        page = client.get(f"/admin/users/user/{user.pk}/change/").content.decode()
        assert user.password not in page  # only masked
        assert 'name="_save"' not in page

    def test_admin_role_cannot_change_anything(self, role_admin, user):
        client = self._client(role_admin)
        me = f"/admin/users/user/{role_admin.pk}/"
        for path in (
            f"{me}change/",
            f"{me}delete/",
            f"{me}password/",
            "/admin/users/user/add/",
            f"/admin/users/customer/{user.customer.pk}/delete/",
        ):
            assert client.post(path, {"is_superuser": "on", "role": "admin"}).status_code == 403, path
        role_admin.refresh_from_db()
        assert role_admin.is_superuser is False

    def test_groups_and_tokens_stay_with_superusers(self, role_admin, admin_user):
        for path in ("auth/group/", "token_blacklist/outstandingtoken/"):
            assert self._client(role_admin).get(f"/admin/{path}").status_code == 403
            assert self._client(admin_user).get(f"/admin/{path}").status_code == 200

    @pytest.mark.parametrize("role", [Role.CUSTOMER, Role.STAFF, Role.MANAGER])
    def test_other_roles_stay_out(self, make_user, role):
        person = make_user(email="p@example.com", role=role)
        assert self._client(person).get("/admin/").status_code == 302
        assert person.get_all_permissions() == set()

    def test_permissions_end_with_the_role(self, role_admin):
        assert role_admin.get_all_permissions() == ADMIN_ROLE_PERMISSIONS
        role_admin.is_active = False
        assert User.objects.get(pk=role_admin.pk).has_perm("users.view_user")
        assert not role_admin.has_perm("users.view_user")

    def test_superuser_keeps_everything(self, admin_user, user):
        page = self._client(admin_user).get(f"/admin/users/user/{user.pk}/change/").content.decode()
        assert 'name="_save"' in page and 'name="is_superuser"' in page and 'name="role"' in page
