from django.urls import path

from . import views

app_name = "payments"

urlpatterns = [
    path("payments/sslcommerz/init/", views.InitPaymentView.as_view(), name="sslcommerz-init"),
    path("payments/sslcommerz/ipn/", views.IPNView.as_view(), name="sslcommerz-ipn"),
    path("payments/sslcommerz/success/", views.SuccessView.as_view(), name="sslcommerz-success"),
    path("payments/sslcommerz/fail/", views.FailView.as_view(), name="sslcommerz-fail"),
    path("payments/sslcommerz/cancel/", views.CancelView.as_view(), name="sslcommerz-cancel"),
    path("payments/<str:number>/status/", views.PaymentStatusView.as_view(), name="payment-status"),
]
