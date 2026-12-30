from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.assistant import knowledge


class Command(BaseCommand):
    help = "Index products, policies and FAQ for the shopping assistant (Celery beat also does this)."

    def handle(self, *args, **options):
        if not settings.ASSISTANT_ENABLED:
            raise CommandError("Set GEMINI_API_KEY first.")
        result = knowledge.sync()
        self.stdout.write(
            self.style.SUCCESS(
                f"{result['total']} pieces of knowledge: {result['updated']} updated, "
                f"{result['removed']} removed."
            )
        )
