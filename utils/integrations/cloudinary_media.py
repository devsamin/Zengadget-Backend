"""
Cloudinary media uploads.

Credentials come from CLOUDINARY_CLOUD_NAME / CLOUDINARY_API_KEY / CLOUDINARY_API_SECRET.
Images are stored under CLOUDINARY_FOLDER/<kind>/ (e.g. zengadget/products/abc123).

Uploads are validated before they leave our server: allowed types are PNG, JPEG and WebP
(checked by the file's real "magic bytes", not by the filename or the browser's Content-Type,
which an attacker controls) and the size limit is MAX_UPLOAD_MB.
"""

import re
from functools import cache
from typing import Any

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, ValidationError

ALLOWED_KINDS = {"products", "categories", "brands", "banners", "settings"}


@cache
def _uploader():
    import cloudinary
    import cloudinary.uploader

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


def sniff_image_type(head: bytes) -> str | None:
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    return None


def validate_image(file) -> None:
    max_bytes = settings.MAX_UPLOAD_MB * 1024 * 1024
    if file.size > max_bytes:
        raise ValidationError(f"Images must be under {settings.MAX_UPLOAD_MB} MB.", code="file_too_large")
    head = file.read(16)
    file.seek(0)
    if sniff_image_type(head) is None:
        raise ValidationError("Use a PNG, JPG or WebP image.", code="invalid_image")


def upload_image(file, *, kind: str) -> dict[str, Any]:
    if kind not in ALLOWED_KINDS:
        raise ValidationError(f"kind must be one of: {', '.join(sorted(ALLOWED_KINDS))}.")
    validate_image(file)
    result = _uploader().upload(
        file,
        folder=f"{settings.CLOUDINARY_FOLDER}/{kind}",
        resource_type="image",
        unique_filename=True,
        overwrite=False,
    )
    return {
        "url": result["secure_url"],
        "public_id": result["public_id"],
        "width": result.get("width"),
        "height": result.get("height"),
    }


_PUBLIC_ID_RE = re.compile(r"/image/upload/(?:[^/]+/)*?(?:v\d+/)?(?P<public_id>[^.]+)\.[a-z0-9]+$")


def public_id_from_url(url: str) -> str | None:
    """res.cloudinary.com/<cloud>/image/upload/v1712/zengadget/products/abc.jpg -> zengadget/products/abc"""
    if f"res.cloudinary.com/{settings.CLOUDINARY_CLOUD_NAME}/" not in (url or ""):
        return None  # not ours (e.g. /images/products/xm4.jpg from the demo data)
    match = _PUBLIC_ID_RE.search(url)
    public_id = match.group("public_id") if match else None
    if public_id and public_id.startswith(f"{settings.CLOUDINARY_FOLDER}/"):
        return public_id
    return None


def delete_image(public_id: str) -> dict:
    return _uploader().destroy(public_id, resource_type="image", invalidate=True)
