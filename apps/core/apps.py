from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = "apps.core"
    label = "core"
    verbose_name = "Core"

    def ready(self):
        # Register OpenAPI extensions and deployment checks (import side effects).
        from utils import schema_extensions  # noqa: F401

        from . import checks  # noqa: F401
