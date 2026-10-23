from django.conf import settings
from django.contrib.auth import password_validation
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer

from .exceptions import EmailNotVerified
from .models import User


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


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------
class UserSerializer(serializers.ModelSerializer):
    """The authenticated user's own profile."""

    class Meta:
        model = User
        fields = ["id", "email", "first_name", "last_name", "is_email_verified", "date_joined"]
        read_only_fields = ["id", "email", "is_email_verified", "date_joined"]


class AdminUserSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = [
            "id",
            "email",
            "first_name",
            "last_name",
            "is_email_verified",
            "is_active",
            "is_staff",
            "date_joined",
            "last_login",
        ]
        read_only_fields = fields


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------
class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, trim_whitespace=False, style={"input_type": "password"})
    password_confirm = serializers.CharField(
        write_only=True, trim_whitespace=False, style={"input_type": "password"}
    )

    class Meta:
        model = User
        fields = ["email", "password", "password_confirm", "first_name", "last_name"]
        extra_kwargs = {"first_name": {"required": False}, "last_name": {"required": False}}

    def validate_email(self, value: str) -> str:
        email = User.objects.normalize_email(value)
        if User.objects.filter(email__iexact=email).exists():
            raise serializers.ValidationError("A user with this email already exists.")
        return email

    def validate(self, attrs):
        _check_passwords_match(attrs, field="password")
        candidate = User(
            email=attrs["email"],
            first_name=attrs.get("first_name", ""),
            last_name=attrs.get("last_name", ""),
        )
        try:
            password_validation.validate_password(attrs["password"], user=candidate)
        except DjangoValidationError as exc:
            raise serializers.ValidationError({"password": list(exc.messages)}) from exc
        return attrs


class LoginSerializer(TokenObtainPairSerializer):
    """SimpleJWT login that also returns the user's profile and enforces email verification."""

    def validate(self, attrs):
        attrs[self.username_field] = User.objects.normalize_email(attrs.get(self.username_field))
        data = super().validate(attrs)
        if settings.REQUIRE_EMAIL_VERIFICATION and not self.user.is_email_verified:
            raise EmailNotVerified()
        data["user"] = UserSerializer(self.user).data
        return data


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
