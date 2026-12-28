"""Permissions inside Django's own /admin site. The API uses `utils.permissions` instead."""

from django.contrib.auth.backends import BaseBackend

from .models import Role

# Read-only on purpose. Accounts are changed in the ZenGadget dashboard, where the rules live
# (keep one active admin, end sessions, invitations). Permission to change users here would let
# an admin tick "superuser" for themselves. Groups and tokens stay superuser-only.
ADMIN_ROLE_PERMISSIONS = frozenset({"users.view_user", "users.view_customer", "users.view_onetimepassword"})


class AdminRoleBackend(BaseBackend):
    """Derives permissions from `User.role`, so there are no permission rows to keep in step."""

    def get_user_permissions(self, user_obj, obj=None):
        if user_obj.is_active and getattr(user_obj, "role", None) == Role.ADMIN:
            return set(ADMIN_ROLE_PERMISSIONS)
        return set()

    def has_module_perms(self, user_obj, app_label):
        return any(perm.startswith(f"{app_label}.") for perm in self.get_user_permissions(user_obj))
