from django.urls import path
from rest_framework.routers import SimpleRouter

from . import views

app_name = "users"

admin_router = SimpleRouter()
admin_router.register("admin/customers", views.AdminCustomerViewSet, basename="admin-customer")
admin_router.register("admin/staff", views.AdminStaffViewSet, basename="admin-staff")

urlpatterns = [
    # Authentication
    path("auth/register/", views.RegisterView.as_view(), name="register"),
    path("auth/login/", views.LoginView.as_view(), name="login"),
    path("auth/token/refresh/", views.TokenRefreshAPIView.as_view(), name="token-refresh"),
    path("auth/logout/", views.LogoutView.as_view(), name="logout"),
    path("auth/email/verify/", views.VerifyEmailView.as_view(), name="email-verify"),
    path("auth/email/resend/", views.ResendVerificationView.as_view(), name="email-resend"),
    path("auth/password/forgot/", views.ForgotPasswordView.as_view(), name="password-forgot"),
    path("auth/password/reset/", views.ResetPasswordView.as_view(), name="password-reset"),
    path("auth/invite/accept/", views.AcceptInvitationView.as_view(), name="invite-accept"),
    path("auth/password/change/", views.ChangePasswordView.as_view(), name="password-change"),
    # The signed-in user
    path("users/me/", views.MeView.as_view(), name="me"),
    *admin_router.urls,
]
