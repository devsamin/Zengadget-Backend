"""
Account business logic. Views stay thin and call these functions.

Rule violations raise `django.core.exceptions.ValidationError`; the API exception handler
turns them into the standard 400 error response.
"""

import secrets
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.settings import api_settings as jwt_settings
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken
from rest_framework_simplejwt.tokens import RefreshToken

from apps.core import activity
from utils.email import send_templated_email

from .exceptions import AccountBlocked
from .models import BD_PHONE_RE, Customer, OneTimePassword, Role, User, normalise_phone

Purpose = OneTimePassword.Purpose

OTP_EMAILS = {
    Purpose.EMAIL_VERIFICATION: ("Verify your email address", "users/emails/email_verification.txt"),
    Purpose.PASSWORD_RESET: ("Your password reset code", "users/emails/password_reset.txt"),
}


# ---------------------------------------------------------------------------
# Tokens
# ---------------------------------------------------------------------------
def issue_tokens(user: User) -> dict[str, str]:
    refresh = RefreshToken.for_user(user)
    # Display hints for the frontend (show/hide admin menu). The server never trusts these:
    # permissions are checked against the database row on every request.
    refresh["role"] = user.role
    refresh["name"] = user.full_name
    return {"refresh": str(refresh), "access": str(refresh.access_token)}


def blacklist_refresh_token(*, user: User, refresh: str) -> None:
    """Revoke one refresh token belonging to `user` (logout)."""
    invalid = ValidationError(
        {"refresh": ValidationError("Token is invalid or expired.", code="token_not_valid")}
    )
    try:
        token = RefreshToken(refresh)
    except TokenError:
        raise invalid from None
    if str(token.get(jwt_settings.USER_ID_CLAIM)) != str(user.pk):
        raise invalid
    token.blacklist()


def blacklist_all_refresh_tokens(user: User) -> None:
    """Revoke every outstanding refresh token for `user` (e.g. after a password change)."""
    tokens = OutstandingToken.objects.filter(
        user=user, expires_at__gt=timezone.now(), blacklistedtoken__isnull=True
    )
    BlacklistedToken.objects.bulk_create(
        [BlacklistedToken(token=token) for token in tokens], ignore_conflicts=True
    )


# ---------------------------------------------------------------------------
# One-time passwords
# ---------------------------------------------------------------------------
def _hash_code(user: User, purpose: str, code: str) -> str:
    return salted_hmac("apps.users.otp", f"{user.pk}:{purpose}:{code}", algorithm="sha256").hexdigest()


def _generate_code() -> str:
    length = settings.OTP_LENGTH
    return f"{secrets.randbelow(10**length):0{length}d}"


def _invalid_code_error() -> ValidationError:
    return ValidationError({"otp": ValidationError("Invalid or expired code.", code="invalid_otp")})


def send_otp(user: User, purpose: str, *, enforce_cooldown: bool = False) -> bool:
    """
    Create a new code for `purpose` (invalidating earlier ones) and email it to the user.
    Returns False when skipped because a code was sent within the resend cooldown.
    """
    now = timezone.now()
    if enforce_cooldown:
        cooldown_start = now - timedelta(seconds=settings.OTP_RESEND_COOLDOWN_SECONDS)
        if OneTimePassword.objects.filter(
            user=user, purpose=purpose, created_at__gte=cooldown_start
        ).exists():
            return False

    code = _generate_code()
    subject, template_name = OTP_EMAILS[purpose]
    with transaction.atomic():
        OneTimePassword.objects.filter(
            user=user, purpose=purpose, consumed_at__isnull=True, expires_at__gt=now
        ).update(expires_at=now)
        OneTimePassword.objects.create(
            user=user,
            purpose=purpose,
            code_hash=_hash_code(user, purpose, code),
            expires_at=now + timedelta(minutes=settings.OTP_EXPIRY_MINUTES),
        )
        send_templated_email(
            subject=subject,
            template_name=template_name,
            context={"user": user, "code": code, "expiry_minutes": settings.OTP_EXPIRY_MINUTES},
            to=[user.email],
        )
    return True


def consume_otp(user: User | None, purpose: str, code: str) -> None:
    """
    Validate and consume the latest code. Failed attempts are counted (and committed) so a
    code is locked after OTP_MAX_ATTEMPTS guesses. Must not be called inside an outer
    transaction that rolls back on error, or the attempt counter would be rolled back too.
    """
    if user is None:
        raise _invalid_code_error()

    with transaction.atomic():
        otp = (
            OneTimePassword.objects.select_for_update()
            .filter(user=user, purpose=purpose, consumed_at__isnull=True, expires_at__gt=timezone.now())
            .order_by("-created_at")
            .first()
        )
        if otp is None or otp.attempts >= settings.OTP_MAX_ATTEMPTS:
            valid = False
        elif constant_time_compare(otp.code_hash, _hash_code(user, purpose, code)):
            otp.consumed_at = timezone.now()
            otp.save(update_fields=["consumed_at", "updated_at"])
            valid = True
        else:
            otp.attempts = F("attempts") + 1
            otp.save(update_fields=["attempts", "updated_at"])
            valid = False

    if not valid:
        raise _invalid_code_error()


def _get_active_user(email: str) -> User | None:
    return User.objects.filter(email__iexact=email, is_active=True).first()


# ---------------------------------------------------------------------------
# Account flows
# ---------------------------------------------------------------------------
def register_user(*, email: str, password: str, name: str, phone: str) -> User:
    """Create the account and its customer profile in one transaction, then email a code."""
    try:
        with transaction.atomic():
            user = User.objects.create_user(email=email, password=password, full_name=name.strip())
            Customer.objects.create(user=user, name=user.full_name, email=user.email, phone=phone)
            activity.record("customer", f"{user.full_name} created an account")
            send_otp(user, Purpose.EMAIL_VERIFICATION)
    except IntegrityError:
        # A concurrent registration with the same email/phone slipped past serializer validation.
        raise ValidationError("An account with this email or phone already exists.", code="unique") from None
    return user


def find_user_for_login(identifier: str) -> User | None:
    """Login accepts an email address or a Bangladeshi mobile number (frontend login form)."""
    value = (identifier or "").strip()
    if "@" in value:
        return User.objects.filter(email__iexact=value).first()
    if BD_PHONE_RE.match(value.replace(" ", "").replace("-", "")):
        customer = (
            Customer.objects.select_related("user")
            .filter(phone=normalise_phone(value), user__isnull=False)
            .first()
        )
        return customer.user if customer else None
    return None


def ensure_can_sign_in(user: User) -> None:
    """Called only after the password was verified, so it never reveals whether an account exists."""
    customer = getattr(user, "customer", None)
    if not user.is_active or (customer is not None and customer.status == Customer.Status.BLOCKED):
        raise AccountBlocked()


# ---------------------------------------------------------------------------
# Customer profile
# ---------------------------------------------------------------------------
def get_or_create_customer_for_user(user: User, *, phone: str = "") -> Customer | None:
    """Back-office accounts have no customer profile until they shop themselves."""
    customer = getattr(user, "customer", None)
    if customer is not None or not phone:
        return customer
    return Customer.objects.create(
        user=user, name=user.full_name or user.email, email=user.email, phone=phone
    )


@transaction.atomic
def update_profile(*, user: User, data: dict) -> User:
    if "name" in data:
        user.full_name = data["name"].strip()
        user.save(update_fields=["full_name", "updated_at"])
    customer = getattr(user, "customer", None)
    profile_fields = {k: data[k] for k in ("phone", "city", "address") if k in data}
    if "name" in data:
        profile_fields["name"] = user.full_name
    if customer is None and profile_fields.get("phone"):
        customer = Customer(user=user, email=user.email, name=user.full_name or user.email)
    if customer is not None and profile_fields:
        for field, value in profile_fields.items():
            setattr(customer, field, value)
        try:
            with transaction.atomic():
                customer.save()
        except IntegrityError:
            raise ValidationError(
                {"phone": ValidationError("Another account already uses this phone number.", code="unique")}
            ) from None
    user.refresh_from_db()
    return user


@transaction.atomic
def set_customer_status(*, customer: Customer, status: str) -> Customer:
    """Block / unblock. Blocking also disables the login and revokes every session."""
    if customer.status == status:
        return customer
    customer.status = status
    customer.save(update_fields=["status", "updated_at"])
    if customer.user_id:
        user = customer.user
        user.is_active = status == Customer.Status.ACTIVE
        user.save(update_fields=["is_active", "updated_at"])
        if status == Customer.Status.BLOCKED:
            blacklist_all_refresh_tokens(user)
    verb = "blocked" if status == Customer.Status.BLOCKED else "unblocked"
    activity.record("customer", f"{customer.name} was {verb}")
    return customer


# ---------------------------------------------------------------------------
# Staff accounts (admin only)
# ---------------------------------------------------------------------------
def _active_admins():
    return User.objects.filter(role=Role.ADMIN, is_active=True)


@transaction.atomic
def invite_staff(*, email: str, name: str, role: str) -> User:
    """Create a back-office account without a password; the person sets it via the reset code."""
    user = User.objects.create_user(email=email, password=None, full_name=name, role=role)
    user.set_unusable_password()
    user.is_email_verified = True  # the reset code proves the mailbox
    user.save(update_fields=["password", "is_email_verified"])
    send_otp(user, Purpose.PASSWORD_RESET)
    return user


@transaction.atomic
def update_staff(*, actor: User, staff: User, data: dict) -> User:
    if staff.pk == actor.pk and ("role" in data or data.get("is_active") is False):
        raise ValidationError("You cannot change your own role or deactivate yourself.", code="self_change")
    demoting_admin = staff.role == Role.ADMIN and (
        data.get("role", Role.ADMIN) != Role.ADMIN or data.get("is_active") is False
    )
    if demoting_admin and not _active_admins().exclude(pk=staff.pk).exists():
        raise ValidationError("The store must keep at least one active admin.", code="last_admin")
    for field in ("full_name", "role", "is_active"):
        if field in data:
            setattr(staff, field, data[field])
    staff.save()
    if data.get("is_active") is False:
        blacklist_all_refresh_tokens(staff)
    return staff


def verify_email(*, email: str, code: str) -> User:
    user = _get_active_user(email)
    if user is not None and user.is_email_verified:
        raise _invalid_code_error()
    consume_otp(user, Purpose.EMAIL_VERIFICATION, code)
    user.is_email_verified = True
    user.save(update_fields=["is_email_verified", "updated_at"])
    return user


def resend_email_verification(*, email: str) -> None:
    """Silently does nothing for unknown/verified accounts to avoid account enumeration."""
    user = _get_active_user(email)
    if user is not None and not user.is_email_verified:
        send_otp(user, Purpose.EMAIL_VERIFICATION, enforce_cooldown=True)


def request_password_reset(*, email: str) -> None:
    """Silently does nothing for unknown accounts to avoid account enumeration."""
    user = _get_active_user(email)
    if user is not None:
        send_otp(user, Purpose.PASSWORD_RESET, enforce_cooldown=True)


def reset_password(*, email: str, code: str, new_password: str) -> None:
    user = _get_active_user(email)
    consume_otp(user, Purpose.PASSWORD_RESET, code)
    with transaction.atomic():
        user.set_password(new_password)
        # Receiving the code proves ownership of the mailbox.
        user.is_email_verified = True
        user.save(update_fields=["password", "is_email_verified", "updated_at"])
        blacklist_all_refresh_tokens(user)


def change_password(*, user: User, new_password: str) -> dict[str, str]:
    """Set a new password, revoke all sessions, and return a fresh token pair."""
    with transaction.atomic():
        user.set_password(new_password)
        user.save(update_fields=["password", "updated_at"])
        blacklist_all_refresh_tokens(user)
        return issue_tokens(user)
