from rest_framework import status
from rest_framework.exceptions import APIException


class EmailNotVerified(APIException):
    status_code = status.HTTP_403_FORBIDDEN
    default_detail = "Email address is not verified. Verify it with the code sent to your inbox."
    default_code = "email_not_verified"
