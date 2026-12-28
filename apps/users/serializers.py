from django.conf import settings
from django.contrib.auth import password_validation
from django.contrib.auth.models import update_last_login
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers

from . import services
from .exceptions import EmailNotVerified, InvalidCredentials
from .models import Customer, OneTimePassword, Role, User, normalise_phone, validate_bd_phone


def _validate_new_password(password: str, user: User) -> None:
    try:
        password_validation.validate_password(password, user=user)
    except DjangoValidationError as exc:
        raise serializers.ValidationError({"new_password": list(exc.messages)}) from exc


def _check_passwords_match(attrs: dict, field: str = "new_password") -> None:
    if attrs[field] != attrs.pop(f"{field}_confirm"):
        raise serializers.ValidationError({f"{field}_confirm": "Passwords do not match."})


class OTPField(serializers.RegexField):
    def __init__(self, **kwargs):
        length = settings.OTP_LENGTH
        super().__init__(
            regex=rf"^\d{{{length}}}$",
            error_messages={"invalid": f"Enter the {length}-digit code."},
            **kwargs,
        )


class PhoneField(serializers.CharField):
    """Validates a Bangladeshi mobile number and returns it normalised (01XXXXXXXXX)."""

    def __init__(self, **kwargs):
        kwargs.setdefault("max_length", 20)
        super().__init__(**kwargs)

    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        try:
            validate_bd_phone(value)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages[0]) from exc
        return normalise_phone(value)


# ---------------------------------------------------------------------------
# The signed-in user
# ---------------------------------------------------------------------------
class UserSerializer(serializers.ModelSerializer):
    """The signed-in user's own profile (frontend `Customer` + account fields)."""

    name = serializers.CharField(source="full_name", read_only=True)
    customer_id = serializers.UUIDField(source="customer.id", read_only=True, default=None)
    phone = serializers.CharField(source="customer.phone", read_only=True, default="")
    city = serializers.CharField(source="customer.city", read_only=True, default="")
    address = serializers.CharField(source="customer.address", read_only=True, default="")
    joined_at = serializers.DateTimeField(source="date_joined", read_only=True)

    class Meta:
        model = User
        fields = [
            "id",
            "email",
            "name",
            "phone",
            "city",
            "address",
            "role",
            "is_email_verified",
            "customer_id",
            "joined_at",
        ]
        read_only_fields = fields


class ProfileUpdateSerializer(serializers.Serializer):
    """Only these fields are writable: never role, email, is_active (mass-assignment guard)."""

    name = serializers.CharField(max_length=150, required=False)
    phone = PhoneField(required=False)
    city = serializers.CharField(max_length=60, required=False, allow_blank=True)
    address = serializers.CharField(max_length=255, required=False, allow_blank=True)


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------
class RegisterSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150)
    email = serializers.EmailField()
    phone = PhoneField()
    password = serializers.CharField(write_only=True, trim_whitespace=False, style={"input_type": "password"})
    password_confirm = serializers.CharField(
        write_only=True, trim_whitespace=False, style={"input_type": "password"}
    )

    def validate_email(self, value: str) -> str:
        email = User.objects.normalize_email(value)
        if User.objects.filter(email__iexact=email).exists():
            raise serializers.ValidationError("An account with this email already exists.")
        return email

    def validate_phone(self, value: str) -> str:
        if Customer.objects.filter(phone=value, user__isnull=False).exists():
            raise serializers.ValidationError("An account with this phone number already exists.")
        return value

    def validate(self, attrs):
        _check_passwords_match(attrs, field="password")
        candidate = User(email=attrs["email"], full_name=attrs["name"])
        try:
            password_validation.validate_password(attrs["password"], user=candidate)
        except DjangoValidationError as exc:
            raise serializers.ValidationError({"password": list(exc.messages)}) from exc
        return attrs


class LoginSerializer(serializers.Serializer):
    """Email or mobile number + password. Same error for unknown account and wrong password."""

    identifier = serializers.CharField(help_text="Email address or Bangladeshi mobile number.")
    password = serializers.CharField(write_only=True, trim_whitespace=False, style={"input_type": "password"})

    def validate(self, attrs):
        user = services.find_user_for_login(attrs["identifier"])
        if user is None:
            # Hash anyway so "no such account" takes as long as "wrong password" (timing leak).
            User().set_password(attrs["password"])
            raise InvalidCredentials()
        if not user.check_password(attrs["password"]):
            raise InvalidCredentials()
        services.ensure_can_sign_in(user)
        if settings.REQUIRE_EMAIL_VERIFICATION and not user.is_email_verified:
            raise EmailNotVerified()
        update_last_login(None, user)
        return {**services.issue_tokens(user), "user": UserSerializer(user).data}


class TokenPairSerializer(serializers.Serializer):
    """Response schema for endpoints that return a fresh JWT pair."""

    refresh = serializers.CharField()
    access = serializers.CharField()


class LoginResponseSerializer(TokenPairSerializer):
    user = UserSerializer()


class LogoutSerializer(serializers.Serializer):
    refresh = serializers.CharField()


class EmailSerializer(serializers.Serializer):
    email = serializers.EmailField()

    def validate_email(self, value: str) -> str:
        return User.objects.normalize_email(value)


class VerifyEmailSerializer(EmailSerializer):
    otp = OTPField()


class PasswordResetSerializer(EmailSerializer):
    otp = OTPField()
    new_password = serializers.CharField(write_only=True, trim_whitespace=False)
    new_password_confirm = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate(self, attrs):
        _check_passwords_match(attrs)
        # Validate against a transient user so the result never depends on whether the
        # account exists (avoids account enumeration through validation messages).
        _validate_new_password(attrs["new_password"], User(email=attrs["email"]))
        return attrs


class ChangePasswordSerializer(serializers.Serializer):
    current_password = serializers.CharField(write_only=True, trim_whitespace=False)
    new_password = serializers.CharField(write_only=True, trim_whitespace=False)
    new_password_confirm = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate_current_password(self, value: str) -> str:
        if not self.context["request"].user.check_password(value):
            raise serializers.ValidationError("Current password is incorrect.")
        return value

    def validate(self, attrs):
        _check_passwords_match(attrs)
        if attrs["new_password"] == attrs["current_password"]:
            raise serializers.ValidationError(
                {"new_password": "New password must differ from the current password."}
            )
        _validate_new_password(attrs["new_password"], self.context["request"].user)
        return attrs


class DetailSerializer(serializers.Serializer):
    """Response schema for endpoints that only return a message."""

    detail = serializers.CharField()


# ---------------------------------------------------------------------------
# Admin: customers (frontend `Customer` + order stats)
# ---------------------------------------------------------------------------
class AdminCustomerSerializer(serializers.ModelSerializer):
    joined_at = serializers.DateTimeField(source="created_at", read_only=True)
    is_guest = serializers.BooleanField(read_only=True)
    orders_count = serializers.IntegerField(read_only=True, default=0)
    total_spent = serializers.IntegerField(read_only=True, default=0)
    last_order_at = serializers.DateTimeField(read_only=True, default=None)
    # The login behind the profile (null for guests).
    account_email = serializers.EmailField(read_only=True, default=None)
    account_role = serializers.CharField(read_only=True, default=None)

    class Meta:
        model = Customer
        fields = [
            "id",
            "name",
            "email",
            "phone",
            "city",
            "address",
            "status",
            "is_guest",
            "joined_at",
            "orders_count",
            "total_spent",
            "last_order_at",
            "account_email",
            "account_role",
        ]
        read_only_fields = fields


class CustomerStatusSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=Customer.Status.choices)


# ---------------------------------------------------------------------------
# Admin: staff accounts
# ---------------------------------------------------------------------------
STAFF_ROLES = [(r.value, r.label) for r in (Role.STAFF, Role.MANAGER, Role.ADMIN)]


class StaffSerializer(serializers.ModelSerializer):
    # No uniqueness check here: what an existing email means is decided in `invite_staff`.
    email = serializers.EmailField()
    name = serializers.CharField(source="full_name", max_length=150)
    role = serializers.ChoiceField(choices=STAFF_ROLES)
    is_invited = serializers.SerializerMethodField(help_text="True until the invitation is accepted.")
    promote_customer = serializers.BooleanField(
        write_only=True,
        default=False,
        help_text="Confirms that an existing customer account may receive the role.",
    )

    class Meta:
        model = User
        fields = [
            "id",
            "email",
            "name",
            "role",
            "is_active",
            "is_invited",
            "last_login",
            "date_joined",
            "promote_customer",
        ]
        read_only_fields = ["id", "is_active", "last_login", "date_joined"]

    def validate_email(self, value):
        return User.objects.normalize_email(value)

    def get_is_invited(self, user) -> bool:
        return not user.has_usable_password()


class StaffInvitationSerializer(serializers.ModelSerializer):
    """A customer who was offered a role and has not accepted yet."""

    email = serializers.EmailField(source="user.email", read_only=True)
    name = serializers.CharField(source="user.full_name", read_only=True)
    role = serializers.ChoiceField(source="invited_role", choices=STAFF_ROLES, read_only=True)

    class Meta:
        model = OneTimePassword
        fields = ["id", "email", "name", "role", "created_at", "expires_at"]
        read_only_fields = fields


class StaffUpdateSerializer(serializers.Serializer):
    name = serializers.CharField(source="full_name", max_length=150, required=False)
    role = serializers.ChoiceField(choices=STAFF_ROLES, required=False)
    is_active = serializers.BooleanField(required=False)
