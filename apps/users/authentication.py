"""Bearer-token authentication for the API."""

from django.utils.translation import gettext_lazy as _
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import AuthenticationFailed

from .models import Role


class RoleAwareJWTAuthentication(JWTAuthentication):
    """
    A session that was opened as a customer never turns into a back-office session. When a customer
    becomes staff they sign in again with the password they chose while accepting the invitation;
    an access token somebody took from the old session is useless at once, not after 15 minutes.
    """

    def get_user(self, validated_token):
        user = super().get_user(validated_token)
        if user.is_back_office and validated_token.get("role") == Role.CUSTOMER:
            raise AuthenticationFailed(_("Your role has changed. Please sign in again."), code="role_changed")
        return user
