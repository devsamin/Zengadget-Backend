from django.urls import path

from . import views

app_name = "dashboard"

urlpatterns = [
    path("admin/dashboard/", views.DashboardView.as_view(), name="dashboard"),
    path("admin/reports/", views.ReportsView.as_view(), name="reports"),
    path("admin/reports/export/", views.ReportExportView.as_view(), name="reports-export"),
    path("admin/notifications/", views.NotificationsView.as_view(), name="notifications"),
    path(
        "admin/notifications/read-all/",
        views.NotificationsReadAllView.as_view(),
        name="notifications-read-all",
    ),
    path("admin/search/", views.AdminSearchView.as_view(), name="admin-search"),
]
