import pytest
from django.urls import reverse
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken

from apps.users.models import OneTimePassword, User

from .conftest import DEFAULT_PASSWORD, extract_otp

pytestmark = pytest.mark.django_db

REGISTER_URL = reverse("users:register")
LOGIN_URL = reverse("users:login")
REFRESH_URL = reverse("users:token-refresh")
LOGOUT_URL = reverse("users:logout")
VERIFY_URL = reverse("users:email-verify")
RESEND_URL = reverse("users:email-resend")


def register(api_client, **overrides):
    payload = {
        "email": "New.User@Example.com",
        "password": DEFAULT_PASSWORD,
        "password_confirm": DEFAULT_PASSWORD,
        "name": "New User",
        "phone": "01812345678",
        **overrides,
    }
    return api_client.post(REGISTER_URL, payload)


def login(api_client, email="user@example.com", password=DEFAULT_PASSWORD):
    return api_client.post(LOGIN_URL, {"identifier": email, "password": password})


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------
class TestRegistration:
    def test_creates_unverified_user_and_emails_otp(
        self, api_client, mailoutbox, django_capture_on_commit_callbacks
    ):
        with django_capture_on_commit_callbacks(execute=True):
            response = register(api_client)

        assert response.status_code == 201
        body = response.json()
        assert body["email"] == "new.user@example.com"
        assert body["isEmailVerified"] is False
        assert body["phone"] == "01812345678"
        assert body["role"] == "customer"
        assert "password" not in body

        user = User.objects.get(email="new.user@example.com")
        assert user.check_password(DEFAULT_PASSWORD)
        assert user.password != DEFAULT_PASSWORD  # hashed

        assert len(mailoutbox) == 1
        assert mailoutbox[0].to == ["new.user@example.com"]
        code = extract_otp(mailoutbox[0])
        otp = OneTimePassword.objects.get(user=user)
        assert code not in otp.code_hash  # only an HMAC is stored

    def test_rejects_duplicate_email_case_insensitively(self, api_client, make_user):
        make_user(email="taken@example.com")
        response = register(api_client, email="TAKEN@example.com")
        assert response.status_code == 400
        assert response.json()["error"]["code"] == "validation_error"
        assert "email" in response.json()["error"]["details"]

    def test_rejects_mismatched_passwords(self, api_client):
        response = register(api_client, password_confirm="Different-Passw0rd!")
        assert response.status_code == 400
        assert "passwordConfirm" in response.json()["error"]["details"]

    @pytest.mark.parametrize("password", ["short", "password123", "12345678901"])
    def test_rejects_weak_passwords(self, api_client, password):
        response = register(api_client, password=password, password_confirm=password)
        assert response.status_code == 400
        assert "password" in response.json()["error"]["details"]

    def test_rejects_invalid_email(self, api_client):
        response = register(api_client, email="not-an-email")
        assert response.status_code == 400
        assert "email" in response.json()["error"]["details"]

    def test_ignores_stale_authorization_header(self, api_client):
        api_client.credentials(HTTP_AUTHORIZATION="Bearer expired.or.garbage")
        assert register(api_client).status_code == 201


# ---------------------------------------------------------------------------
# Email verification
# ---------------------------------------------------------------------------
class TestEmailVerification:
    def _register_and_get_code(self, api_client, mailoutbox, capture):
        with capture(execute=True):
            register(api_client)
        return extract_otp(mailoutbox[-1])

    def test_verifies_with_valid_code(self, api_client, mailoutbox, django_capture_on_commit_callbacks):
        code = self._register_and_get_code(api_client, mailoutbox, django_capture_on_commit_callbacks)

        response = api_client.post(VERIFY_URL, {"email": "new.user@example.com", "otp": code})

        assert response.status_code == 200
        assert User.objects.get(email="new.user@example.com").is_email_verified is True
        # Codes are single-use.
        response = api_client.post(VERIFY_URL, {"email": "new.user@example.com", "otp": code})
        assert response.status_code == 400

    def test_rejects_wrong_code_and_locks_after_max_attempts(
        self, api_client, mailoutbox, django_capture_on_commit_callbacks, settings
    ):
        code = self._register_and_get_code(api_client, mailoutbox, django_capture_on_commit_callbacks)
        wrong = "000000" if code != "000000" else "111111"

        for _ in range(settings.OTP_MAX_ATTEMPTS):
            response = api_client.post(VERIFY_URL, {"email": "new.user@example.com", "otp": wrong})
            assert response.status_code == 400
            assert response.json()["error"]["details"]["otp"] == ["Invalid or expired code."]

        # Even the correct code is refused once the attempt limit is reached.
        response = api_client.post(VERIFY_URL, {"email": "new.user@example.com", "otp": code})
        assert response.status_code == 400
        assert User.objects.get(email="new.user@example.com").is_email_verified is False

    def test_unknown_email_gets_same_error_as_wrong_code(self, api_client):
        response = api_client.post(VERIFY_URL, {"email": "ghost@example.com", "otp": "123456"})
        assert response.status_code == 400
        assert response.json()["error"]["details"]["otp"] == ["Invalid or expired code."]

    def test_rejects_malformed_code(self, api_client):
        response = api_client.post(VERIFY_URL, {"email": "a@example.com", "otp": "12ab"})
        assert response.status_code == 400
        assert "otp" in response.json()["error"]["details"]

    def test_resend_invalidates_previous_code(
        self, api_client, mailoutbox, django_capture_on_commit_callbacks, settings
    ):
        settings.OTP_RESEND_COOLDOWN_SECONDS = 0
        first = self._register_and_get_code(api_client, mailoutbox, django_capture_on_commit_callbacks)
        with django_capture_on_commit_callbacks(execute=True):
            response = api_client.post(RESEND_URL, {"email": "new.user@example.com"})
        assert response.status_code == 200
        second = extract_otp(mailoutbox[-1])

        if first != second:
            response = api_client.post(VERIFY_URL, {"email": "new.user@example.com", "otp": first})
            assert response.status_code == 400
        response = api_client.post(VERIFY_URL, {"email": "new.user@example.com", "otp": second})
        assert response.status_code == 200

    def test_resend_respects_cooldown(self, api_client, mailoutbox, django_capture_on_commit_callbacks):
        self._register_and_get_code(api_client, mailoutbox, django_capture_on_commit_callbacks)
        with django_capture_on_commit_callbacks(execute=True):
            response = api_client.post(RESEND_URL, {"email": "new.user@example.com"})
        assert response.status_code == 200
        assert len(mailoutbox) == 1  # still within cooldown, no new email

    def test_resend_does_not_reveal_unknown_accounts(
        self, api_client, mailoutbox, django_capture_on_commit_callbacks
    ):
        with django_capture_on_commit_callbacks(execute=True):
            response = api_client.post(RESEND_URL, {"email": "ghost@example.com"})
        assert response.status_code == 200
        assert len(mailoutbox) == 0


# ---------------------------------------------------------------------------
# Login, refresh, logout
# ---------------------------------------------------------------------------
class TestLogin:
    def test_returns_tokens_and_profile(self, api_client, user):
        response = login(api_client, email="USER@example.com")
        assert response.status_code == 200
        body = response.json()
        assert {"access", "refresh", "user"} <= body.keys()
        assert body["user"]["email"] == user.email

    def test_rejects_wrong_password(self, api_client, user):
        response = login(api_client, password="wrong-password")
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "invalid_credentials"

    def test_rejects_inactive_user(self, api_client, make_user):
        make_user(is_active=False)
        assert login(api_client).status_code == 403

    def test_blocks_unverified_user_when_verification_required(self, api_client, make_user):
        make_user(is_email_verified=False)
        response = login(api_client)
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "email_not_verified"

    def test_allows_unverified_user_when_verification_disabled(self, api_client, make_user, settings):
        settings.REQUIRE_EMAIL_VERIFICATION = False
        make_user(is_email_verified=False)
        assert login(api_client).status_code == 200

    def test_missing_fields_use_standard_error_format(self, api_client):
        response = api_client.post(LOGIN_URL, {})
        assert response.status_code == 400
        error = response.json()["error"]
        assert error["code"] == "validation_error"
        assert set(error["details"]) == {"identifier", "password"}


class TestRefreshAndLogout:
    def test_refresh_rotates_and_blacklists_old_token(self, api_client, user):
        refresh = login(api_client).json()["refresh"]

        response = api_client.post(REFRESH_URL, {"refresh": refresh})
        assert response.status_code == 200
        assert {"access", "refresh"} <= response.json().keys()

        # The old refresh token was blacklisted on rotation.
        response = api_client.post(REFRESH_URL, {"refresh": refresh})
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "token_not_valid"

    def test_logout_blacklists_refresh_token(self, api_client, user):
        tokens = login(api_client).json()
        api_client.credentials(HTTP_AUTHORIZATION=f"Bearer {tokens['access']}")

        response = api_client.post(LOGOUT_URL, {"refresh": tokens["refresh"]})

        assert response.status_code == 204
        assert BlacklistedToken.objects.filter(token__user=user).count() == 1
        api_client.credentials()
        assert api_client.post(REFRESH_URL, {"refresh": tokens["refresh"]}).status_code == 401

    def test_logout_requires_authentication(self, api_client, user):
        refresh = login(api_client).json()["refresh"]
        response = api_client.post(LOGOUT_URL, {"refresh": refresh})
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "not_authenticated"

    def test_cannot_logout_another_users_token(self, api_client, user, make_user):
        make_user(email="other@example.com")
        other_refresh = login(api_client, email="other@example.com").json()["refresh"]
        access = login(api_client).json()["access"]
        api_client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")

        response = api_client.post(LOGOUT_URL, {"refresh": other_refresh})

        assert response.status_code == 400
        assert not BlacklistedToken.objects.exists()

    def test_logout_rejects_garbage_token(self, auth_client):
        response = auth_client.post(LOGOUT_URL, {"refresh": "garbage"})
        assert response.status_code == 400
        assert "refresh" in response.json()["error"]["details"]

    def test_invalid_access_token_is_rejected(self, api_client):
        api_client.credentials(HTTP_AUTHORIZATION="Bearer invalid")
        response = api_client.get(reverse("users:me"))
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "token_not_valid"


class TestStoreAccounts:
    def test_register_creates_linked_customer_profile(self, api_client, django_capture_on_commit_callbacks):
        from apps.users.models import Customer

        with django_capture_on_commit_callbacks(execute=True):
            assert register(api_client).status_code == 201
        customer = Customer.objects.get(user__email="new.user@example.com")
        assert customer.phone == "01812345678"
        assert customer.name == "New User"

    @pytest.mark.parametrize("phone", ["12345", "02812345678", "0181234567"])
    def test_register_rejects_non_bangladeshi_mobile(self, api_client, phone):
        response = register(api_client, phone=phone)
        assert response.status_code == 400
        assert "phone" in response.json()["error"]["details"]

    def test_register_rejects_phone_owned_by_another_account(self, api_client, user):
        response = register(api_client, phone="+8801711111111")
        assert response.status_code == 400
        assert "phone" in response.json()["error"]["details"]

    def test_login_with_phone_number(self, api_client, user):
        response = login(api_client, email="01711111111")
        assert response.status_code == 200
        assert response.json()["user"]["email"] == user.email

    def test_login_with_international_phone_format(self, api_client, user):
        assert login(api_client, email="+880 1711-111111").status_code == 200

    def test_unknown_account_gets_same_error_as_wrong_password(self, api_client, user):
        unknown = login(api_client, email="ghost@example.com").json()
        wrong = login(api_client, password="wrong-password").json()
        assert unknown == wrong

    def test_blocked_customer_cannot_sign_in(self, api_client, user):
        user.customer.status = "blocked"
        user.customer.save()
        response = login(api_client)
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "account_blocked"

    def test_access_token_carries_role_and_name_hints(self, api_client, admin_user):
        import jwt

        access = login(api_client, email=admin_user.email).json()["access"]
        claims = jwt.decode(access, options={"verify_signature": False})
        assert claims["role"] == "admin"
        assert claims["name"] == "Ada Admin"
