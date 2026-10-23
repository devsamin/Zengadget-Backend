"""
Cloudinary media uploads (optional).

Setup:
    pip install -r requirements/optional.txt   # or just `cloudinary`
    CLOUDINARY_CLOUD_NAME / CLOUDINARY_API_KEY / CLOUDINARY_API_SECRET in the environment

Usage:
    from utils.integrations.cloudinary_media import upload_file
    result = upload_file(request.FILES["avatar"], folder="avatars")
    url, public_id = result["secure_url"], result["public_id"]
"""

from functools import cache
from typing import Any

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured


@cache
def _uploader():
    try:
        import cloudinary
        import cloudinary.uploader
    except ImportError as exc:
        raise ImproperlyConfigured(
            "Cloudinary support requires the 'cloudinary' package (requirements/optional.txt)."
        ) from exc

    credentials = (
        settings.CLOUDINARY_CLOUD_NAME,
        settings.CLOUDINARY_API_KEY,
        settings.CLOUDINARY_API_SECRET,
    )
    if not all(credentials):
        raise ImproperlyConfigured(
            "Set CLOUDINARY_CLOUD_NAME, CLOUDINARY_API_KEY and CLOUDINARY_API_SECRET to use Cloudinary."
        )
    cloudinary.config(
        cloud_name=settings.CLOUDINARY_CLOUD_NAME,
        api_key=settings.CLOUDINARY_API_KEY,
        api_secret=settings.CLOUDINARY_API_SECRET,
        secure=True,
    )
    return cloudinary.uploader


def upload_file(file, *, folder: str | None = None, resource_type: str = "auto", **options: Any) -> dict:
    """Upload a file (path, URL, bytes or file-like object). Returns Cloudinary's response."""
    if folder:
        options["folder"] = folder
    return _uploader().upload(file, resource_type=resource_type, **options)


def delete_file(public_id: str, *, resource_type: str = "image") -> dict:
    """Delete an uploaded asset by its public ID."""
    return _uploader().destroy(public_id, resource_type=resource_type)
