"""Who receives back-office emails (low stock, daily report)."""

from django.conf import settings


def store_notify_emails() -> list[str]:
    if settings.STORE_NOTIFY_EMAILS:
        return list(settings.STORE_NOTIFY_EMAILS)
    from apps.users.models import Role, User

    return list(
        User.objects.filter(role__in=[Role.ADMIN, Role.MANAGER], is_active=True).values_list(
            "email", flat=True
        )
    )
