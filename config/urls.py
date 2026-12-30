from importlib.util import find_spec

from django.conf import settings
from django.contrib import admin
from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularRedocView, SpectacularSwaggerView

admin.site.site_header = "ZenGadget administration"
admin.site.site_title = "ZenGadget admin"

API_APPS = [
    "users",
    "catalog",
    "inventory",
    "marketing",
    "content",
    "cart",
    "orders",
    "payments",
    "reviews",
    "dashboard",
    "assistant",
]

urlpatterns = [
    path(settings.ADMIN_URL, admin.site.urls),
    path("api/health/", include("apps.core.urls")),
    *[
        path("api/v1/", include(f"apps.{app}.urls"))
        for app in API_APPS
        if find_spec(f"apps.{app}.urls") is not None
    ],
]

if settings.API_DOCS_ENABLED:
    urlpatterns += [
        path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
        path("api/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="swagger-ui"),
        path("api/redoc/", SpectacularRedocView.as_view(url_name="schema"), name="redoc"),
    ]

# JSON error pages for non-DRF routes (unknown URLs, crashes outside DRF views).
handler404 = "utils.exceptions.json_page_not_found"
handler500 = "utils.exceptions.json_server_error"
