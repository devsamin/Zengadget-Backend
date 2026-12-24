from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = "apps.core"
    label = "core"
    verbose_name = "Core"

    def ready(self):
        # Register OpenAPI extensions (import side effect).
        from utils import schema_extensions  # noqa: F401
