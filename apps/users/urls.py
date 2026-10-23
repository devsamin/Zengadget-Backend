from django.urls import path

from . import views

app_name = "users"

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
    path("auth/password/change/", views.ChangePasswordView.as_view(), name="password-change"),
    # Users
    path("users/me/", views.MeView.as_view(), name="me"),
    path("users/", views.UserListView.as_view(), name="user-list"),
]
