"""
Role-based access control.

Roles form a ladder for back-office features:  customer (0) < staff (1) < manager (2) < admin (3).

The role is always read from the database row loaded for this request (SimpleJWT loads the
user on every request), never from the token payload. Demoting or blocking someone therefore
takes effect immediately, even while their old access token is still unexpired.
"""

from rest_framework.permissions import SAFE_METHODS, BasePermission

ROLE_RANK = {"customer": 0, "staff": 1, "manager": 2, "admin": 3}


def has_role(user, minimum: str) -> bool:
    return bool(
        user
        and user.is_authenticated
        and user.is_active
        and ROLE_RANK.get(getattr(user, "role", ""), -1) >= ROLE_RANK[minimum]
    )


class HasMinRole(BasePermission):
    min_role = "staff"
    message = "You do not have permission to perform this action."

    def has_permission(self, request, view):
        return has_role(request.user, self.min_role)


class IsStaffRole(HasMinRole):
    min_role = "staff"


class IsManagerRole(HasMinRole):
    min_role = "manager"


class IsAdminRole(HasMinRole):
    min_role = "admin"


class StaffReadManagerWrite(BasePermission):
    """Staff may read (GET/HEAD/OPTIONS); creating, editing and deleting needs a manager."""

    message = "You do not have permission to perform this action."

    def has_permission(self, request, view):
        minimum = "staff" if request.method in SAFE_METHODS else "manager"
        return has_role(request.user, minimum)
