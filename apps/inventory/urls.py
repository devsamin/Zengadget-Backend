from django.urls import path

from . import views

app_name = "inventory"

urlpatterns = [
    path("admin/inventory/", views.InventoryListView.as_view(), name="inventory-list"),
    path("admin/inventory/adjust/", views.StockAdjustView.as_view(), name="inventory-adjust"),
    path("admin/inventory/logs/", views.InventoryLogListView.as_view(), name="inventory-logs"),
]
