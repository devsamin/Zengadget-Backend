"""
Account business logic. Views stay thin and call these functions.

Rule violations raise `django.core.exceptions.ValidationError`; the API exception handler
turns them into the standard 400 error response.
"""

import secrets
from datetime import timedelta
from urllib.parse import quote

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
from utils.exceptions import Conflict

from .exceptions import AccountBlocked
from .models import (
    BD_PHONE_RE,
    INVITATION_ROLES,
    Customer,
    OneTimePassword,
    Role,
    User,
    normalise_phone,
)

Purpose = OneTimePassword.Purpose

OTP_EMAILS = {
    Purpose.EMAIL_VERIFICATION: ("Verify your email address", "users/emails/email_verification.txt"),
    Purpose.PASSWORD_RESET: ("Your password reset code", "users/emails/password_reset.txt"),
    **dict.fromkeys(
        INVITATION_ROLES, ("You're invited to join ZenGadget", "users/emails/staff_invitation.txt")
    ),
}
INVITATION_PURPOSES = {role: purpose for purpose, role in INVITATION_ROLES.items()}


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


def _code_lifetime(purpose: str) -> tuple[timedelta, str]:
    """How long a code works, and the same in words for the email."""
    if purpose in INVITATION_ROLES:  # people do not sit waiting for an invitation
        hours = settings.STAFF_INVITE_EXPIRY_HOURS
        return timedelta(hours=hours), f"{hours} hour{'' if hours == 1 else 's'}"
    minutes = settings.OTP_EXPIRY_MINUTES
    return timedelta(minutes=minutes), f"{minutes} minutes"


def send_otp(
    user: User, purpose: str, *, enforce_cooldown: bool = False, context: dict | None = None
) -> bool:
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
    lifetime, expires_in = _code_lifetime(purpose)
    subject, template_name = OTP_EMAILS[purpose]
    with transaction.atomic():
        OneTimePassword.objects.filter(
            user=user, purpose=purpose, consumed_at__isnull=True, expires_at__gt=now
        ).update(expires_at=now)
        OneTimePassword.objects.create(
            user=user,
            purpose=purpose,
            code_hash=_hash_code(user, purpose, code),
            expires_at=now + lifetime,
        )
        send_templated_email(
            subject=subject,
            template_name=template_name,
            context={"user": user, "code": code, "expires_in": expires_in, **(context or {})},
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
    if customer.user_id and customer.user.is_back_office:
        # Managers may block customers, but this would switch off a colleague's (even an admin's)
        # account and skip the rules in `update_staff`.
        raise ValidationError(
            "This person has a staff account. An admin can switch it off under Staff accounts.",
            code="staff_account",
        )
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


def pending_invitations():
    """Unanswered invitations whose code still works, newest first."""
    return (
        OneTimePassword.objects.filter(
            purpose__in=INVITATION_ROLES,
            consumed_at__isnull=True,
            expires_at__gt=timezone.now(),
            attempts__lt=settings.OTP_MAX_ATTEMPTS,
        )
        .select_related("user")
        .order_by("-created_at")
    )


def _withdraw_invitations(user: User) -> None:
    pending_invitations().filter(user=user).update(expires_at=timezone.now())


def _send_invitation(user: User, role: str) -> None:
    _withdraw_invitations(user)  # an earlier one may have offered another role
    send_otp(
        user,
        INVITATION_PURPOSES[role],
        context={
            "role": Role(role).label,
            "existing_customer": user.role == Role.CUSTOMER,
            "accept_url": f"{settings.FRONTEND_URL}/accept-invite?email={quote(user.email)}",
        },
    )


@transaction.atomic
def invite_staff(
    *, actor: User, email: str, name: str, role: str, promote_customer: bool = False
) -> tuple[User, bool]:
    """
    Invite someone to the back office. Returns (user, created).

    * New email: an account with the role but without a password, so nobody can sign in to it
      until the invitation is accepted.
    * Existing customer: only with `promote_customer`, and nothing changes until they accept with
      the code from their own mailbox. Whoever merely knows (or guessed) the customer's password
      therefore never gains the role.
    * Invited before but never accepted: a new code, for the role chosen now.
    """
    user = User.objects.select_for_update().filter(email__iexact=email).first()
    if user is None:
        try:
            with transaction.atomic():
                user = User.objects.create_user(email=email, password=None, full_name=name, role=role)
        except IntegrityError:  # invited (or signed up) in a parallel request
            raise ValidationError(
                {"email": ValidationError("An account with this email already exists.", code="unique")}
            ) from None
        user.is_email_verified = True  # the code proves the mailbox
        user.save(update_fields=["is_email_verified"])
        created = True
    else:
        created = False
        customer = getattr(user, "customer", None)
        if not user.is_active or (customer is not None and customer.status == Customer.Status.BLOCKED):
            raise ValidationError(
                {"email": ValidationError("This account is switched off or blocked.", code="inactive")}
            )
        if user.role == Role.CUSTOMER:
            if not promote_customer:
                raise Conflict(
                    f"{user.full_name or user.email} already has a customer account with this email.",
                    code="customer_exists",
                )
        elif user.has_usable_password():
            raise ValidationError(
                {
                    "email": ValidationError(
                        "This person already has a staff account. Change the role in the staff list.",
                        code="unique",
                    )
                }
            )
        else:
            user = update_staff(actor=actor, staff=user, data={"full_name": name, "role": role})
    _send_invitation(user, role)
    activity.record("customer", f"{actor.get_full_name()} invited {user.email} as {Role(role).label}")
    return user, created


def accept_invitation(*, email: str, code: str, new_password: str) -> User:
    """
    Prove the mailbox with the code, set a password and, for a customer, receive the role.
    The customer profile, orders, cart and wishlist stay on the same account.
    """
    user = _get_active_user(email)
    invitation = pending_invitations().filter(user=user).first() if user else None
    if invitation is None:
        raise _invalid_code_error()
    consume_otp(user, invitation.purpose, code)
    with transaction.atomic():
        # Read again under a lock: an admin may have blocked the account in the meantime.
        user = User.objects.select_for_update().get(pk=user.pk)
        ensure_can_sign_in(user)
        if user.role == Role.CUSTOMER:
            user.role = invitation.invited_role
        user.set_password(new_password)
        user.is_email_verified = True
        user.save()
        blacklist_all_refresh_tokens(user)
        activity.record("customer", f"{user.email} joined the team as {Role(user.role).label}")
    return user


def cancel_invitation(*, actor: User, invitation: OneTimePassword) -> None:
    _withdraw_invitations(invitation.user)
    activity.record(
        "customer", f"{actor.get_full_name()} cancelled the invitation of {invitation.user.email}"
    )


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
    if staff.role != Role.ADMIN:
        staff.is_superuser = False  # or a demoted admin would keep all of Django's admin site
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
