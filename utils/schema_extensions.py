"""drf-spectacular extensions.

The cart and wishlist views use simplejwt's `JWTStatelessUserAuthentication` (no user
lookup per request). It takes the very same bearer token as `JWTAuthentication`, so we
point it at the existing `jwtAuth` scheme instead of registering a second, duplicate
scheme: Swagger then asks for the token once and uses it everywhere.
"""

from drf_spectacular.contrib.rest_framework_simplejwt import SimpleJWTScheme
from drf_spectacular.extensions import OpenApiAuthenticationExtension


class RoleAwareJWTScheme(SimpleJWTScheme):
    target_class = "apps.users.authentication.RoleAwareJWTAuthentication"


class StatelessJWTScheme(OpenApiAuthenticationExtension):
    target_class = "rest_framework_simplejwt.authentication.JWTStatelessUserAuthentication"
    name = []  # register no component of our own; reuse "jwtAuth"
    priority = 1

    def get_security_definition(self, auto_schema):
        return []

    def get_security_requirement(self, auto_schema):
        return {"jwtAuth": []}
