from django.urls import path

from . import views

app_name = "orders"

urlpatterns = [
    path("checkout/", views.CheckoutView.as_view(), name="checkout"),
    path("orders/", views.MyOrderListView.as_view(), name="my-orders"),
    path("orders/track/", views.TrackOrderView.as_view(), name="track-order"),
    path("orders/<str:number>/", views.MyOrderDetailView.as_view(), name="my-order"),
    path("orders/<str:number>/cancel/", views.MyOrderCancelView.as_view(), name="my-order-cancel"),
    path("admin/orders/", views.AdminOrderListView.as_view(), name="admin-orders"),
    path("admin/orders/<str:number>/", views.AdminOrderDetailView.as_view(), name="admin-order"),
    path(
        "admin/orders/<str:number>/status/", views.AdminOrderStatusView.as_view(), name="admin-order-status"
    ),
]
