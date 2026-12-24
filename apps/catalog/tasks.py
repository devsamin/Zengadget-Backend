import logging

from celery import shared_task

from utils.integrations.cloudinary_media import delete_image, public_id_from_url

logger = logging.getLogger(__name__)


@shared_task(bind=True, max_retries=3, default_retry_delay=60)
def delete_cloudinary_images(self, urls: list[str]) -> int:
    """
    Remove a deleted product's images from Cloudinary. Runs in the background because it is a
    slow external call the admin should not wait for. Idempotent: deleting an already
    deleted image just returns "not found".
    """
    deleted = 0
    for url in urls:
        public_id = public_id_from_url(url)
        if not public_id:
            continue
        try:
            delete_image(public_id)
            deleted += 1
        except Exception as exc:
            if self.request.is_eager or self.request.retries >= self.max_retries:
                logger.error("Could not delete Cloudinary image %s: %s", public_id, exc.__class__.__name__)
                continue
            raise self.retry(exc=exc) from None
    return deleted
