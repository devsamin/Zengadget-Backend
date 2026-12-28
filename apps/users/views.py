from django.db.models import Count, F, Max, Q, Sum, Value
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework_simplejwt.views import TokenRefreshView

from utils.permissions import IsAdminRole, StaffReadManagerWrite

from . import services
from .models import Customer, Role, User
from .serializers import (
    AdminCustomerSerializer,
    ChangePasswordSerializer,
    CustomerStatusSerializer,
    DetailSerializer,
    EmailSerializer,
    LoginResponseSerializer,
    LoginSerializer,
    LogoutSerializer,
    PasswordResetSerializer,
    ProfileUpdateSerializer,
    RegisterSerializer,
    StaffInvitationSerializer,
    StaffSerializer,
    StaffUpdateSerializer,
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
    """Create a customer account (name, email, phone, password). A 6-digit code is emailed."""

    serializer_class = RegisterSerializer
    throttle_scope = "auth_register"

    @extend_schema(responses={201: UserSerializer})
    def post(self, request):
        data = self.get_validated_data(request)
        user = services.register_user(
            email=data["email"], password=data["password"], name=data["name"], phone=data["phone"]
        )
        return Response(UserSerializer(user).data, status=status.HTTP_201_CREATED)


@extend_schema(tags=["auth"])
class LoginView(PublicAuthView):
    """Sign in with email **or** mobile number. Returns a JWT pair and the user profile."""

    serializer_class = LoginSerializer
    throttle_scope = "auth_login"

    @extend_schema(responses={200: LoginResponseSerializer})
    def post(self, request):
        return Response(self.get_validated_data(request))


@extend_schema(tags=["auth"])
class TokenRefreshAPIView(TokenRefreshView):
    """Exchange a refresh token for a new pair (the old refresh token is blacklisted)."""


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


@extend_schema(tags=["auth"], responses={200: DetailSerializer})
class AcceptInvitationView(PublicAuthView):
    """Accept a staff invitation: the emailed code plus a new password."""

    serializer_class = PasswordResetSerializer
    throttle_scope = "auth_otp"

    def post(self, request):
        data = self.get_validated_data(request)
        services.accept_invitation(email=data["email"], code=data["otp"], new_password=data["new_password"])
        return Response({"detail": "Invitation accepted. Please sign in."})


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
# The signed-in user
# ---------------------------------------------------------------------------
@extend_schema(tags=["account"])
class MeView(generics.GenericAPIView):
    """Read or update the signed-in user's profile (name, phone, city, address)."""

    permission_classes = [IsAuthenticated]
    serializer_class = UserSerializer

    def get_user(self):
        return User.objects.select_related("customer").get(pk=self.request.user.pk)

    def get(self, request):
        return Response(UserSerializer(self.get_user()).data)

    @extend_schema(request=ProfileUpdateSerializer, responses={200: UserSerializer})
    def patch(self, request):
        serializer = ProfileUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = services.update_profile(user=self.get_user(), data=serializer.validated_data)
        return Response(UserSerializer(User.objects.select_related("customer").get(pk=user.pk)).data)


# ---------------------------------------------------------------------------
# Admin: customers
# ---------------------------------------------------------------------------
REVENUE_EXCLUDED = ["Cancelled", "Returned"]


def customers_with_stats():
    """One query: each customer with order count, money spent (minus cancelled/returned), last order."""
    return Customer.objects.annotate(
        orders_count=Count("orders", distinct=True),
        total_spent=Coalesce(Sum("orders__total", filter=~Q(orders__status__in=REVENUE_EXCLUDED)), Value(0)),
        last_order_at=Max("orders__created_at"),
        account_email=F("user__email"),
        account_role=F("user__role"),
    )


@extend_schema(
    tags=["admin-sales"],
    parameters=[
        OpenApiParameter("search", str, description="Name, email or phone."),
        OpenApiParameter("status", str, enum=["active", "blocked"]),
        OpenApiParameter("guest", bool, description="true = guests only, false = registered only."),
        OpenApiParameter(
            "ordering", str, enum=["created_at", "-created_at", "-total_spent", "-orders_count", "name"]
        ),
    ],
)
class AdminCustomerViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """Customers (registered and guest). Staff can read; managers can block/unblock."""

    serializer_class = AdminCustomerSerializer
    permission_classes = [StaffReadManagerWrite]
    filter_backends = []

    def get_queryset(self):
        qs = customers_with_stats()
        params = self.request.query_params
        if search := params.get("search", "").strip():
            qs = qs.filter(
                Q(name__icontains=search) | Q(email__icontains=search) | Q(phone__icontains=search)
            )
        if params.get("status") in Customer.Status.values:
            qs = qs.filter(status=params["status"])
        if params.get("guest") in ("true", "false"):
            qs = qs.filter(user__isnull=params["guest"] == "true")
        ordering = params.get("ordering", "-created_at")
        allowed = {"created_at", "-created_at", "-total_spent", "-orders_count", "name"}
        return qs.order_by(ordering if ordering in allowed else "-created_at", "-created_at")

    @extend_schema(request=CustomerStatusSerializer, responses={200: AdminCustomerSerializer})
    def partial_update(self, request, pk=None):
        customer = self.get_object()
        serializer = CustomerStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        services.set_customer_status(customer=customer, status=serializer.validated_data["status"])
        return Response(AdminCustomerSerializer(customers_with_stats().get(pk=customer.pk)).data)


# ---------------------------------------------------------------------------
# Admin: staff accounts
# ---------------------------------------------------------------------------
@extend_schema(tags=["admin-dashboard"])
class AdminStaffViewSet(viewsets.ModelViewSet):
    """Back-office accounts (admin only). Invited people receive an email code to set their password."""

    serializer_class = StaffSerializer
    permission_classes = [IsAdminRole]
    http_method_names = ["get", "post", "patch", "delete"]
    search_fields = ["email", "full_name"]
    ordering_fields = ["date_joined", "email", "role"]
    ordering = ["-date_joined"]
    filterset_fields = ["role", "is_active"]

    def get_queryset(self):
        return User.objects.exclude(role=Role.CUSTOMER)

    @extend_schema(responses={201: StaffSerializer, 202: DetailSerializer})
    def create(self, request):
        """
        201: a new account was created and invited. 202: an existing account was sent an invitation.
        An email that belongs to a customer answers 409 `customer_exists` until `promoteCustomer`
        is true; the customer gets the role only after accepting with the emailed code.
        """
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        user, created = services.invite_staff(
            actor=request.user,
            email=data["email"],
            name=data["full_name"],
            role=data["role"],
            promote_customer=data["promote_customer"],
        )
        if not created:
            return Response({"detail": "Invitation sent."}, status=status.HTTP_202_ACCEPTED)
        return Response(StaffSerializer(user).data, status=status.HTTP_201_CREATED)

    @extend_schema(responses=StaffInvitationSerializer(many=True))
    @action(detail=False, pagination_class=None, filter_backends=[])
    def invitations(self, request):
        """Customers who were offered a role and have not accepted yet."""
        pending = services.pending_invitations().filter(user__role=Role.CUSTOMER)
        return Response(StaffInvitationSerializer(pending, many=True).data)

    @extend_schema(request=None, responses={204: None})
    @action(detail=False, methods=["delete"], url_path=r"invitations/(?P<invitation_id>\d+)")
    def cancel_invitation(self, request, invitation_id):
        """Withdraw an unanswered invitation; its code stops working."""
        invitation = get_object_or_404(services.pending_invitations(), pk=invitation_id)
        services.cancel_invitation(actor=request.user, invitation=invitation)
        return Response(status=status.HTTP_204_NO_CONTENT)

    @extend_schema(request=StaffUpdateSerializer, responses={200: StaffSerializer})
    def partial_update(self, request, pk=None):
        staff = self.get_object()
        serializer = StaffUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        services.update_staff(actor=request.user, staff=staff, data=serializer.validated_data)
        return Response(StaffSerializer(staff).data)

    def destroy(self, request, pk=None):
        """Deactivates the account (history such as order notes keeps pointing at it)."""
        staff = self.get_object()
        services.update_staff(actor=request.user, staff=staff, data={"is_active": False})
        return Response(status=status.HTTP_204_NO_CONTENT)
