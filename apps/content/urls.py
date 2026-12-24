from django.urls import path

from . import views

app_name = "content"

urlpatterns = [
    path("storefront/home/", views.HomeView.as_view(), name="home"),
    path("storefront/settings/", views.PublicSettingsView.as_view(), name="public-settings"),
    path("contact/", views.ContactView.as_view(), name="contact"),
    path("admin/settings/", views.AdminSettingsView.as_view(), name="admin-settings"),
    path("admin/content/", views.AdminSiteContentView.as_view(), name="admin-content"),
    path("admin/home-sections/", views.AdminHomeSectionsView.as_view(), name="admin-home-sections"),
]
