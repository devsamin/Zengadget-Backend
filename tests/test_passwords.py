import pytest
from django.urls import reverse

from apps.users.services import issue_tokens

from .conftest import DEFAULT_PASSWORD, extract_otp

pytestmark = pytest.mark.django_db

FORGOT_URL = reverse("users:password-forgot")
RESET_URL = reverse("users:password-reset")
CHANGE_URL = reverse("users:password-change")
REFRESH_URL = reverse("users:token-refresh")
LOGIN_URL = reverse("users:login")
NEW_PASSWORD = "An0ther-Str0ng-Pass!"


class TestForgotAndResetPassword:
    def _request_code(self, api_client, mailoutbox, capture, email="user@example.com"):
        with capture(execute=True):
            response = api_client.post(FORGOT_URL, {"email": email})
        assert response.status_code == 200
        return extract_otp(mailoutbox[-1])

    def test_full_reset_flow(self, api_client, user, mailoutbox, django_capture_on_commit_callbacks):
        old_refresh = issue_tokens(user)["refresh"]
        code = self._request_code(api_client, mailoutbox, django_capture_on_commit_callbacks)

        response = api_client.post(
            RESET_URL,
            {
                "email": "user@example.com",
                "otp": code,
                "new_password": NEW_PASSWORD,
                "new_password_confirm": NEW_PASSWORD,
            },
        )

        assert response.status_code == 200
        user.refresh_from_db()
        assert user.check_password(NEW_PASSWORD)
        # Existing sessions are revoked.
        assert api_client.post(REFRESH_URL, {"refresh": old_refresh}).status_code == 401
        assert (
            api_client.post(LOGIN_URL, {"identifier": user.email, "password": NEW_PASSWORD}).status_code
            == 200
        )

    def test_unknown_email_gets_generic_response_and_no_email(
        self, api_client, mailoutbox, django_capture_on_commit_callbacks
    ):
        with django_capture_on_commit_callbacks(execute=True):
            response = api_client.post(FORGOT_URL, {"email": "ghost@example.com"})
        assert response.status_code == 200
        assert len(mailoutbox) == 0

    def test_known_and_unknown_emails_get_identical_responses(self, api_client, user):
        known = api_client.post(FORGOT_URL, {"email": user.email})
        unknown = api_client.post(FORGOT_URL, {"email": "ghost@example.com"})
        assert known.status_code == unknown.status_code == 200
        assert known.json() == unknown.json()

    def test_rejects_wrong_code(self, api_client, user, mailoutbox, django_capture_on_commit_callbacks):
        code = self._request_code(api_client, mailoutbox, django_capture_on_commit_callbacks)
        wrong = "000000" if code != "000000" else "111111"
        response = api_client.post(
            RESET_URL,
            {
                "email": user.email,
                "otp": wrong,
                "new_password": NEW_PASSWORD,
                "new_password_confirm": NEW_PASSWORD,
            },
        )
        assert response.status_code == 400
        user.refresh_from_db()
        assert user.check_password(DEFAULT_PASSWORD)

    def test_email_verification_code_cannot_reset_password(
        self, api_client, make_user, mailoutbox, django_capture_on_commit_callbacks
    ):
        from apps.users.models import OneTimePassword
        from apps.users.services import send_otp

        user = make_user(is_email_verified=False)
        with django_capture_on_commit_callbacks(execute=True):
            send_otp(user, OneTimePassword.Purpose.EMAIL_VERIFICATION)
        code = extract_otp(mailoutbox[-1])

        response = api_client.post(
            RESET_URL,
            {
                "email": user.email,
                "otp": code,
                "new_password": NEW_PASSWORD,
                "new_password_confirm": NEW_PASSWORD,
            },
        )
        assert response.status_code == 400

    def test_rejects_weak_new_password(self, api_client, user):
        response = api_client.post(
            RESET_URL,
            {"email": user.email, "otp": "123456", "new_password": "123", "new_password_confirm": "123"},
        )
        assert response.status_code == 400
        assert "newPassword" in response.json()["error"]["details"]


class TestChangePassword:
    def test_changes_password_and_rotates_sessions(self, auth_client, api_client, user):
        old_refresh = issue_tokens(user)["refresh"]

        response = auth_client.post(
            CHANGE_URL,
            {
                "current_password": DEFAULT_PASSWORD,
                "new_password": NEW_PASSWORD,
                "new_password_confirm": NEW_PASSWORD,
            },
        )

        assert response.status_code == 200
        assert {"access", "refresh"} <= response.json().keys()
        user.refresh_from_db()
        assert user.check_password(NEW_PASSWORD)
        assert api_client.post(REFRESH_URL, {"refresh": old_refresh}).status_code == 401
        assert api_client.post(REFRESH_URL, {"refresh": response.json()["refresh"]}).status_code == 200

    def test_rejects_incorrect_current_password(self, auth_client, user):
        response = auth_client.post(
            CHANGE_URL,
            {
                "current_password": "wrong",
                "new_password": NEW_PASSWORD,
                "new_password_confirm": NEW_PASSWORD,
            },
        )
        assert response.status_code == 400
        assert "currentPassword" in response.json()["error"]["details"]

    def test_rejects_reusing_current_password(self, auth_client):
        response = auth_client.post(
            CHANGE_URL,
            {
                "current_password": DEFAULT_PASSWORD,
                "new_password": DEFAULT_PASSWORD,
                "new_password_confirm": DEFAULT_PASSWORD,
            },
        )
        assert response.status_code == 400
        assert "newPassword" in response.json()["error"]["details"]

    def test_requires_authentication(self, api_client):
        response = api_client.post(CHANGE_URL, {})
        assert response.status_code == 401
