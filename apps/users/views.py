from drf_spectacular.utils import extend_schema
from rest_framework import generics, status
from rest_framework.permissions import AllowAny, IsAdminUser, IsAuthenticated
from rest_framework.response import Response
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

from . import services
from .models import User
from .serializers import (
    AdminUserSerializer,
    ChangePasswordSerializer,
    DetailSerializer,
    EmailSerializer,
    LoginResponseSerializer,
    LoginSerializer,
    LogoutSerializer,
    PasswordResetSerializer,
    RegisterSerializer,
    TokenPairSerializer,
    UserSerializer,
    VerifyEmailSerializer,
)

GENERIC_EMAIL_SENT = "If an eligible account exists for this email, a code has been sent."


class PublicAuthView(generics.GenericAPIView):
    """Base for unauthenticated endpoints. Ignores Authorization headers so a stale token
    sent by a client never blocks registration, login or password recovery."""

    authentication_classes = []
    permission_classes = [AllowAny]

    def get_validated_data(self, request) -> dict:
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return serializer.validated_data


# ---------------------------------------------------------------------------
# Registration & login
# ---------------------------------------------------------------------------
@extend_schema(tags=["auth"])
class RegisterView(PublicAuthView):
    serializer_class = RegisterSerializer
    throttle_scope = "auth_register"

    @extend_schema(responses={201: UserSerializer})
    def post(self, request):
        data = self.get_validated_data(request)
        user = services.register_user(
            email=data["email"],
            password=data["password"],
            first_name=data.get("first_name", ""),
            last_name=data.get("last_name", ""),
        )
        return Response(UserSerializer(user).data, status=status.HTTP_201_CREATED)


@extend_schema(tags=["auth"], responses={200: LoginResponseSerializer})
class LoginView(TokenObtainPairView):
    serializer_class = LoginSerializer
    throttle_scope = "auth_login"


@extend_schema(tags=["auth"])
class TokenRefreshAPIView(TokenRefreshView):
    pass


@extend_schema(tags=["auth"])
class LogoutView(generics.GenericAPIView):
    serializer_class = LogoutSerializer
    permission_classes = [IsAuthenticated]

    @extend_schema(responses={204: None})
    def post(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        services.blacklist_refresh_token(user=request.user, refresh=serializer.validated_data["refresh"])
        return Response(status=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------------------
# Email verification
# ---------------------------------------------------------------------------
@extend_schema(tags=["auth"], responses={200: DetailSerializer})
class VerifyEmailView(PublicAuthView):
    serializer_class = VerifyEmailSerializer
    throttle_scope = "auth_otp"

    def post(self, request):
        data = self.get_validated_data(request)
        services.verify_email(email=data["email"], code=data["otp"])
        return Response({"detail": "Email address verified."})


@extend_schema(tags=["auth"], responses={200: DetailSerializer})
class ResendVerificationView(PublicAuthView):
    serializer_class = EmailSerializer
    throttle_scope = "auth_otp"

    def post(self, request):
        data = self.get_validated_data(request)
        services.resend_email_verification(email=data["email"])
        return Response({"detail": GENERIC_EMAIL_SENT})


# ---------------------------------------------------------------------------
# Passwords
# ---------------------------------------------------------------------------
@extend_schema(tags=["auth"], responses={200: DetailSerializer})
class ForgotPasswordView(PublicAuthView):
    serializer_class = EmailSerializer
    throttle_scope = "auth_otp"

    def post(self, request):
        data = self.get_validated_data(request)
        services.request_password_reset(email=data["email"])
        return Response({"detail": GENERIC_EMAIL_SENT})


@extend_schema(tags=["auth"], responses={200: DetailSerializer})
class ResetPasswordView(PublicAuthView):
    serializer_class = PasswordResetSerializer
    throttle_scope = "auth_otp"

    def post(self, request):
        data = self.get_validated_data(request)
        services.reset_password(email=data["email"], code=data["otp"], new_password=data["new_password"])
        return Response({"detail": "Password has been reset. Please log in again."})


@extend_schema(tags=["auth"], responses={200: TokenPairSerializer})
class ChangePasswordView(generics.GenericAPIView):
    """Change the password, revoke all existing refresh tokens and return a new pair."""

    serializer_class = ChangePasswordSerializer
    permission_classes = [IsAuthenticated]
    throttle_scope = "auth_password"

    def post(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        tokens = services.change_password(
            user=request.user, new_password=serializer.validated_data["new_password"]
        )
        return Response(tokens)


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------
@extend_schema(tags=["users"])
class MeView(generics.RetrieveUpdateAPIView):
    """Read or update the authenticated user's profile."""

    serializer_class = UserSerializer
    permission_classes = [IsAuthenticated]

    def get_object(self):
        return self.request.user


@extend_schema(tags=["users"])
class UserListView(generics.ListAPIView):
    """Admin-only, paginated user list with filtering, search and ordering."""

    queryset = User.objects.all()
    serializer_class = AdminUserSerializer
    permission_classes = [IsAdminUser]
    filterset_fields = ["is_active", "is_staff", "is_email_verified"]
    search_fields = ["email", "first_name", "last_name"]
    ordering_fields = ["date_joined", "email", "last_login"]
    ordering = ["-date_joined"]
