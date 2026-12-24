from rest_framework import status
from rest_framework.exceptions import APIException


class EmailNotVerified(APIException):
    status_code = status.HTTP_403_FORBIDDEN
    default_detail = "Email address is not verified. Verify it with the code sent to your inbox."
    default_code = "email_not_verified"


class AccountBlocked(APIException):
    status_code = status.HTTP_403_FORBIDDEN
    default_detail = "This account is blocked. Please contact support."
    default_code = "account_blocked"


class InvalidCredentials(APIException):
    """Wrong email/phone or password. Always 401, also on views that skip authentication."""

    status_code = status.HTTP_401_UNAUTHORIZED
    default_detail = "Invalid email/phone or password."
    default_code = "invalid_credentials"
