"""Write entries to the admin notification feed (frontend `withActivity`)."""

from .models import Activity


def record(type: str, message: str) -> Activity:
    return Activity.objects.create(type=type, message=message[:255])
