import re
import uuid

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower
from django.utils import timezone

from apps.core.models import TimeStampedModel

from .managers import UserManager

# Bangladeshi mobile number: 01XXXXXXXXX with an optional +88 / 88 prefix (frontend `isBdPhone`).
BD_PHONE_RE = re.compile(r"^(\+?88)?01[3-9]\d{8}$")


def normalise_phone(value: str) -> str:
    """'+880 1711-000000' -> '01711000000' (frontend `normalisePhone`)."""
    cleaned = re.sub(r"[\s-]", "", value or "")
    return re.sub(r"^\+?88", "", cleaned)


def validate_bd_phone(value: str) -> None:
    if not BD_PHONE_RE.match(re.sub(r"[\s-]", "", value or "")):
        raise ValidationError("Enter a valid Bangladeshi mobile number (01XXXXXXXXX).", code="invalid_phone")


class Role(models.TextChoices):
    CUSTOMER = "customer", "Customer"
    STAFF = "staff", "Staff"
    MANAGER = "manager", "Manager"
    ADMIN = "admin", "Admin"


class User(AbstractUser):
    """Email-based account. `username`, `first_name` and `last_name` are replaced by `full_name`."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    username = None
    first_name = None
    last_name = None
    full_name = models.CharField(max_length=150, blank=True)
    email = models.EmailField("email address", unique=True)
    role = models.CharField(max_length=16, choices=Role.choices, default=Role.CUSTOMER, db_index=True)
    is_email_verified = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    USERNAME_FIELD = "email"
    EMAIL_FIELD = "email"
    REQUIRED_FIELDS = []

    objects = UserManager()

    class Meta:
        ordering = ["-date_joined"]
        constraints = [
            models.UniqueConstraint(Lower("email"), name="users_user_email_ci_unique"),
        ]

    def __str__(self):
        return self.email

    def save(self, *args, **kwargs):
        # Only admins may enter Django's /admin site. Keeping this in one place means a role
        # change can never leave a stale is_staff flag behind.
        self.is_staff = self.role == Role.ADMIN or self.is_superuser
        super().save(*args, **kwargs)

    def get_full_name(self):
        return self.full_name or self.email

    def get_short_name(self):
        return (self.full_name or self.email).split(" ")[0]

    @property
    def is_back_office(self) -> bool:
        return self.role in (Role.STAFF, Role.MANAGER, Role.ADMIN)


class Customer(models.Model):
    """
    Everyone who shops: registered customers (user set) AND guests who checked out without an
    account (user empty, recognised by phone number). Orders point here, so the admin
    Customers page shows guest buyers too, exactly like the frontend.

    Phone uniqueness is split in two partial indexes: one registered profile per phone and one
    guest profile per phone. A guest profile is never silently merged into a new account,
    because anyone could type someone else's phone number at checkout.
    """

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        BLOCKED = "blocked", "Blocked"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="customer"
    )
    name = models.CharField(max_length=150)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=14, validators=[validate_bd_phone])
    city = models.CharField(max_length=60, blank=True)
    address = models.CharField(max_length=255, blank=True)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.ACTIVE, db_index=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["phone"], condition=Q(user__isnull=False), name="customer_registered_phone_unique"
            ),
            models.UniqueConstraint(
                fields=["phone"], condition=Q(user__isnull=True), name="customer_guest_phone_unique"
            ),
        ]
        indexes = [models.Index(Lower("email"), name="customer_email_lower_idx")]

    def __str__(self):
        return f"{self.name} ({self.phone})"

    def save(self, *args, **kwargs):
        self.phone = normalise_phone(self.phone)
        self.email = (self.email or "").strip().lower()
        super().save(*args, **kwargs)

    @property
    def is_guest(self) -> bool:
        return self.user_id is None


class OneTimePassword(TimeStampedModel):
    """
    A short numeric code emailed to a user. Only an HMAC of the code is stored, so a
    database leak does not reveal usable codes.
    """

    class Purpose(models.TextChoices):
        EMAIL_VERIFICATION = "email_verification", "Email verification"
        PASSWORD_RESET = "password_reset", "Password reset"
        # The offered role is part of the purpose, so a code can only ever grant that role.
        INVITE_STAFF = "invite_staff", "Invitation as staff"
        INVITE_MANAGER = "invite_manager", "Invitation as manager"
        INVITE_ADMIN = "invite_admin", "Invitation as admin"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="one_time_passwords"
    )
    purpose = models.CharField(max_length=32, choices=Purpose.choices)
    code_hash = models.CharField(max_length=128)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    consumed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["user", "purpose", "-created_at"])]

    def __str__(self):
        return f"{self.get_purpose_display()} code for {self.user_id}"

    @property
    def invited_role(self) -> str | None:
        """The role this invitation offers; None for every other kind of code."""
        return INVITATION_ROLES.get(self.purpose)

    @property
    def is_usable(self) -> bool:
        return (
            self.consumed_at is None
            and self.expires_at > timezone.now()
            and self.attempts < settings.OTP_MAX_ATTEMPTS
        )


INVITATION_ROLES = {
    OneTimePassword.Purpose.INVITE_STAFF: Role.STAFF,
    OneTimePassword.Purpose.INVITE_MANAGER: Role.MANAGER,
    OneTimePassword.Purpose.INVITE_ADMIN: Role.ADMIN,
}
