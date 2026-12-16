import uuid
import logging
from email.utils import parseaddr
from typing import Annotated, Optional
from fastapi import APIRouter, Depends, HTTPException, status, BackgroundTasks, Request
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import select, or_, case
from sqlalchemy.exc import IntegrityError
from supabase import create_client, Client

from app.config import settings
from app.database import AsyncSessionLocal
from app.deps import CurrentUser, DBSession, bearer_scheme, verify_supabase_token
from app.models.user import User, Company, UserRole, VendorProfile, CustomerProfile, BrokerProfile
from app.models.machine import Machine, MachineStatus
from app.models.subscription import Subscription, SubscriptionPlan
from app.schemas.user import (
    RegisterRequest, ForgotPasswordRequest,
    VerifyOtpRequest, ResetPasswordRequest,
    UserResponse, UpdateUserPreferencesRequest,
    UpdateVendorProfileRequest, UpdateCustomerProfileRequest,
    UpdateBrokerProfileRequest,
)
from app.core.rate_limiter import (
    limiter, check_auth_rate_limit, auth_backoff_tracker,
    get_authenticated_user_key, get_client_ip
)

logger = logging.getLogger(__name__)

router = APIRouter()


def get_supabase() -> Client:
    return create_client(settings.SUPABASE_URL, settings.SUPABASE_SERVICE_ROLE_KEY)


def _raise_if_rejected_password(err: Exception) -> None:
    """Translate Supabase Auth weak/leaked password rejections into clear 400 errors."""
    msg = str(err or "").lower()
    code = str(getattr(err, "code", "") or "").lower()
    status_code = getattr(err, "status", None)
    if (
        "weak" in code
        or "pwned" in msg
        or "leaked" in msg
        or "compromised" in msg
        or "weak_password" in msg
        or "easy to guess" in msg
        or status_code == 422
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This password has appeared in a known data breach or is too weak. Please choose a stronger, unique password.",
        )


# ── POST /auth/request-account ───────────────────────────────
# Registration is now gated — users submit a request via /account-requests
# This route is kept for backwards compatibility but returns a helpful error
@router.post("/register", status_code=status.HTTP_410_GONE)
async def register_deprecated():
    """Deprecated. Use POST /account-requests to request access."""
    raise HTTPException(
        status_code=status.HTTP_410_GONE,
        detail="Direct registration is disabled. Please request access at /request-access.",
    )


# ── POST /auth/change-password ────────────────────────────────
class ChangePasswordRequest(BaseModel):
    new_password: str = Field(min_length=8, max_length=128)
    confirm_password: str = Field(min_length=8, max_length=128)


@router.post("/change-password", status_code=status.HTTP_200_OK)
async def change_password(
    request: Request,
    payload: ChangePasswordRequest,
    background_tasks: BackgroundTasks,
    current_user: CurrentUser,
    db: DBSession,
):
    """Force-change password. Clears must_change_password flag on success."""
    await check_auth_rate_limit(request, current_user.email)
    import re
    from app.services.email_service import send_welcome_email, send_password_changed_email

    was_unverified = not bool(current_user.is_verified)

    if payload.new_password != payload.confirm_password:
        raise HTTPException(status_code=400, detail="Passwords do not match.")
    if len(payload.new_password) < 8:
        raise HTTPException(status_code=400, detail="Password must be at least 8 characters.")
    if not re.search(r"[A-Z]", payload.new_password):
        raise HTTPException(status_code=400, detail="Password must contain at least one uppercase letter.")
    if not re.search(r"[0-9]", payload.new_password):
        raise HTTPException(status_code=400, detail="Password must contain at least one number.")

    # Check 24-hour expiration if temporary password was issued
    if current_user.temp_password_expires_at:
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        exp = current_user.temp_password_expires_at
        if not exp.tzinfo:
            exp = exp.replace(tzinfo=timezone.utc)
        if exp < now:
            raise HTTPException(
                status_code=400,
                detail="Your temporary password has expired (valid for 24 hours). Please use 'Forgot Password' on the login screen to receive an OTP reset code.",
            )

    # Update password in Supabase Auth
    supabase = get_supabase()
    try:
        supabase.auth.admin.update_user_by_id(
            str(current_user.auth_uid),
            {
                "password": payload.new_password,
                "app_metadata": {"must_change_password": False},
            },
        )
    except Exception as e:
        _raise_if_rejected_password(e)
        logger.error(f"Supabase password update failed for user {current_user.id}: {e}")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Password update service temporarily unavailable. Please try again.",
        )

    # Clear the must_change_password flag & expiry, mark verified & reset failed attempts
    current_user.must_change_password = False
    current_user.temp_password_expires_at = None
    current_user.is_verified = True
    current_user.failed_login_attempts = 0
    await db.commit()

    if current_user.email:
        if was_unverified:
            role_val = current_user.role.value if hasattr(current_user.role, "value") else str(current_user.role)
            background_tasks.add_task(
                send_welcome_email,
                current_user.email,
                current_user.full_name or "Partner",
                role_val,
            )
        background_tasks.add_task(
            send_password_changed_email,
            current_user.email,
            current_user.full_name,
        )

    return {"message": "Password updated successfully."}


# ── POST /auth/pre-login-check ────────────────────────────────
class PreLoginCheckRequest(BaseModel):
    email: EmailStr


@router.post("/pre-login-check", status_code=status.HTTP_200_OK)
async def pre_login_check(
    request: Request,
    payload: PreLoginCheckRequest,
    db: DBSession,
):
    """Check if account is blocked before login attempt. Applies rate limit with exponential backoff."""
    await check_auth_rate_limit(request, payload.email)
    email_clean = str(payload.email).strip().lower()
    result = await db.execute(select(User).where(User.email == email_clean))
    user = result.scalar_one_or_none()

    if not user:
        return {"blocked": False, "attempts_remaining": 4, "is_verified": False}

    if user.is_banned:
        return {
            "blocked": True,
            "attempts_remaining": 0,
            "is_verified": user.is_verified,
            "message": "This account is blocked due to security reasons. Please request account reactivation.",
        }

    attempts_left = max(0, 4 - (user.failed_login_attempts or 0))
    return {
        "blocked": False,
        "attempts_remaining": attempts_left,
        "is_verified": user.is_verified,
    }


# ── POST /auth/login-failed ───────────────────────────────────
class LoginFailedRequest(BaseModel):
    email: EmailStr


@router.post("/login-failed", status_code=status.HTTP_200_OK)
async def login_failed(
    request: Request,
    payload: LoginFailedRequest,
    db: DBSession,
):
    """Increment failed login attempts (max 4). Block account if attempts exhausted."""
    await check_auth_rate_limit(request, payload.email)
    email_clean = str(payload.email).strip().lower()
    result = await db.execute(select(User).where(User.email == email_clean))
    user = result.scalar_one_or_none()

    if not user:
        return {
            "blocked": False,
            "attempts_remaining": 3,
            "message": "Incorrect password. You have 3 attempts remaining before your account is blocked.",
        }

    if user.is_banned:
        return {
            "blocked": True,
            "attempts_remaining": 0,
            "message": "This account has been blocked due to multiple failed login attempts. Please request account reactivation.",
        }

    user.failed_login_attempts = (user.failed_login_attempts or 0) + 1

    if user.failed_login_attempts >= 4:
        user.is_banned = True
        user.failed_login_attempts = 4
        await db.commit()
        return {
            "blocked": True,
            "attempts_remaining": 0,
            "message": "Your account has been blocked after 4 failed password attempts. You can request account reactivation using your registered email.",
        }

    attempts_left = 4 - user.failed_login_attempts
    await db.commit()
    return {
        "blocked": False,
        "attempts_remaining": attempts_left,
        "message": f"Incorrect password. You have {attempts_left} attempt{'s' if attempts_left != 1 else ''} remaining before your account is blocked.",
    }


# ── POST /auth/login-success ──────────────────────────────────
class LoginSuccessRequest(BaseModel):
    email: str = Field(default="", max_length=255)

    @field_validator("email", mode="before")
    @classmethod
    def normalize_email(cls, value: object) -> str:
        if value is None:
            return ""
        raw = str(value).strip()
        if not raw:
            return ""
        _, parsed = parseaddr(raw)
        return (parsed or raw).strip().lower()


@router.post("/login-success", status_code=status.HTTP_200_OK)
async def login_success(
    request: Request,
    payload: LoginSuccessRequest,
    db: DBSession,
    credentials: Annotated[Optional[HTTPAuthorizationCredentials], Depends(bearer_scheme)] = None,
):
    """Handle successful login: activate/verify user, reset failed attempts counter & rate limit backoffs."""
    from datetime import datetime, timezone
    email_clean = str(payload.email or "").strip().lower()
    user: Optional[User] = None

    if email_clean:
        if "@" not in email_clean:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid email format.",
            )
        await auth_backoff_tracker.reset_key(f"account:{email_clean}")
        await auth_backoff_tracker.reset_key(f"ip:{get_client_ip(request)}")

        result = await db.execute(select(User).where(User.email == email_clean))
        user = result.scalar_one_or_none()

    if user is None and credentials is not None:
        # Resolve user from verified Supabase session (e.g., phone-number login with empty email payload)
        user = await verify_supabase_token(credentials, db)
        if user and user.email and not email_clean:
            await auth_backoff_tracker.reset_key(f"account:{user.email.strip().lower()}")
            await auth_backoff_tracker.reset_key(f"ip:{get_client_ip(request)}")

    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required to complete login verification.",
        )

    if user.is_banned:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Your account is blocked. Please request account reactivation.",
        )

    # Check 24-hour expiration of temporary password if applicable
    if user.temp_password_expires_at:
        now = datetime.now(timezone.utc)
        exp = user.temp_password_expires_at
        if not exp.tzinfo:
            exp = exp.replace(tzinfo=timezone.utc)
        if exp < now:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Your temporary password has expired (valid for 24 hours). Please request a new temporary password on the login screen or use 'Forgot Password'.",
            )

    # First login / valid login sets user to verified and resets failed attempts
    user.is_verified = True
    user.failed_login_attempts = 0
    await db.commit()

    return {
        "success": True,
        "must_change_password": user.must_change_password,
        "is_verified": user.is_verified,
    }


# ── POST /auth/request-temporary-password ──────────────────────
class RequestTemporaryPasswordPayload(BaseModel):
    email: EmailStr


@router.post("/request-temporary-password", status_code=status.HTTP_200_OK)
async def request_temporary_password(
    request: Request,
    payload: RequestTemporaryPasswordPayload,
    background_tasks: BackgroundTasks,
    db: DBSession,
):
    """Request an expiring 6-digit verification code to prove email ownership before temporary password issuance."""
    await check_auth_rate_limit(request, payload.email)
    import secrets
    from datetime import datetime, timezone, timedelta
    from app.models.password_reset_otp import PasswordResetOTP
    from app.services.email_service import send_temporary_password_otp_email

    email_clean = str(payload.email).strip().lower()
    result = await db.execute(select(User).where(User.email == email_clean))
    user = result.scalar_one_or_none()

    if not user:
        return {
            "success": True,
            "requires_otp": True,
            "message": "If an eligible account exists for this email, a 6-digit verification code has been sent to your email.",
        }

    if user.is_banned:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Your account is blocked. Please submit an account reactivation request.",
        )

    # Check eligibility: user must have must_change_password=True, or not yet verified (first login pending).
    is_eligible = (
        bool(user.must_change_password)
        or not user.is_verified
    )
    if not is_eligible:
        return {
            "success": False,
            "eligible": False,
            "requires_otp": False,
            "message": "This account already has an active permanent password. Please use 'Forgot Password' on the login page to reset your credentials.",
        }

    # Invalidate previous unused OTPs for this email
    prior_otps = await db.execute(
        select(PasswordResetOTP).where(
            PasswordResetOTP.email == email_clean,
            PasswordResetOTP.is_used == False,
        )
    )
    for prior in prior_otps.scalars().all():
        prior.is_used = True

    # Generate 6-digit numeric OTP valid for 15 minutes
    otp_code = "".join(secrets.choice("0123456789") for _ in range(6))
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=15)
    otp_entry = PasswordResetOTP(
        id=uuid.uuid4(),
        email=email_clean,
        otp=otp_code,
        expires_at=expires_at,
        is_used=False,
    )
    db.add(otp_entry)
    await db.commit()

    background_tasks.add_task(
        send_temporary_password_otp_email,
        email_clean,
        otp_code,
        user.full_name,
    )

    return {
        "success": True,
        "eligible": True,
        "requires_otp": True,
        "message": "A 6-digit verification code has been sent to your email. Enter the code to receive your temporary password.",
    }


# ── POST /auth/verify-temporary-password-otp ───────────────────
class VerifyTemporaryPasswordOtpPayload(BaseModel):
    email: EmailStr
    otp: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")


@router.post("/verify-temporary-password-otp", status_code=status.HTTP_200_OK)
async def verify_temporary_password_otp(
    request: Request,
    payload: VerifyTemporaryPasswordOtpPayload,
    background_tasks: BackgroundTasks,
    db: DBSession,
):
    """Verify proof of email ownership using OTP, then safely issue a fresh 24h temporary password."""
    await check_auth_rate_limit(request, payload.email)
    from datetime import datetime, timezone, timedelta
    from app.models.password_reset_otp import PasswordResetOTP
    from app.routers.account_requests import _gen_temp_password
    from app.services.email_service import send_temporary_password_reissued_email
    from app.services.auth_sync import sync_supabase_user_password
    from supabase import create_client

    email_clean = str(payload.email).strip().lower()

    # 1. Find User with row lock to serialize attempts and check status / eligibility
    user_result = await db.execute(
        select(User)
        .where(User.email == email_clean)
        .with_for_update()
    )
    user = user_result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")

    if user.is_banned:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Your account is blocked. Please submit an account reactivation request.",
        )

    # Recheck the exact same account eligibility rule used by /request-temporary-password
    is_eligible = (
        bool(user.must_change_password)
        or not user.is_verified
    )
    if not is_eligible:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This account already has an active permanent password. Please use 'Forgot Password' on the login page to reset your credentials.",
        )

    # 2. Verify OTP record with pessimistic row lock
    result = await db.execute(
        select(PasswordResetOTP)
        .where(
            PasswordResetOTP.email == email_clean,
            PasswordResetOTP.otp == payload.otp.strip(),
            PasswordResetOTP.is_used == False,
        )
        .order_by(PasswordResetOTP.created_at.desc())
        .with_for_update()
    )
    otp_record = result.scalars().first()
    if not otp_record or not otp_record.is_valid():
        # Consume bounded attempt budget for incorrect OTP guesses before rejection
        # Serialized under User row lock: no lost updates across concurrent requests
        user.failed_login_attempts = (user.failed_login_attempts or 0) + 1
        if user.failed_login_attempts >= 4:
            user.is_banned = True
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired verification code. Please request a new one.",
        )

    # 3. Mark OTP as used
    otp_record.is_used = True

    # 4. Revalidate eligibility under synchronization immediately before updating Supabase credentials
    await db.refresh(user)
    is_still_eligible = (
        bool(user.must_change_password)
        or not user.is_verified
    )
    if not is_still_eligible or user.is_banned:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This account already has an active permanent password. Please use 'Forgot Password' on the login page to reset your credentials.",
        )

    # 5. Generate fresh 24h temporary password
    temp_password = _gen_temp_password()

    # 6. Sync/reconcile with Supabase Auth
    supabase = create_client(settings.SUPABASE_URL, settings.SUPABASE_SERVICE_ROLE_KEY)
    try:
        auth_uid, was_created = sync_supabase_user_password(
            supabase,
            user.email,
            temp_password,
            current_auth_uid=user.auth_uid,
            must_change_password=True,
        )
    except Exception as e:
        logger.error("Failed to sync Supabase password for %s: %s", user.email, e)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Authentication service temporarily unavailable. Please try again.",
        )

    # 7. Update user record
    user.auth_uid = auth_uid
    user.failed_login_attempts = 0
    user.must_change_password = True
    user.temp_password_expires_at = datetime.now(timezone.utc) + timedelta(hours=24)

    # 8. Commit with compensating rollback if local commit fails
    try:
        await db.commit()
    except Exception as commit_err:
        await db.rollback()
        if was_created:
            try:
                supabase.auth.admin.delete_user(str(auth_uid))
            except Exception as cleanup_err:
                logger.warning("Failed to clean up orphan Supabase user: %s", cleanup_err)
        logger.error("Commit failed during temporary password issuance for %s: %s", user.email, commit_err)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to commit credentials update. Please try again.",
        )

    # 9. Reset rate limit counters on successful identity verification (best-effort)
    try:
        from app.core.rate_limiter import auth_backoff_tracker, get_client_ip
        try:
            await auth_backoff_tracker.reset_key(f"account:{email_clean}")
        except Exception as e:
            logger.warning("Failed to reset account backoff key for %s: %s", email_clean, e)
        try:
            await auth_backoff_tracker.reset_key(f"ip:{get_client_ip(request)}")
        except Exception as e:
            logger.warning("Failed to reset IP backoff key for %s: %s", email_clean, e)
    except Exception as tracker_err:
        logger.warning("Rate limiter tracker unavailable: %s", tracker_err)

    # 10. Dispatch temporary password email in background
    background_tasks.add_task(
        send_temporary_password_reissued_email,
        user.email,
        user.full_name or "User",
        temp_password,
    )

    return {
        "success": True,
        "message": "Identity verified! A fresh temporary password (valid for 24 hours) has been sent to your email address.",
    }


# ── POST /auth/request-reactivation ───────────────────────────
class ReactivationRequestPayload(BaseModel):
    email: EmailStr


@router.post("/request-reactivation", status_code=status.HTTP_200_OK)
async def request_reactivation(
    request: Request,
    payload: ReactivationRequestPayload,
    background_tasks: BackgroundTasks,
    db: DBSession,
):
    """Send OTP for account reactivation verification to user's registered email."""
    await check_auth_rate_limit(request, payload.email)
    import secrets
    from datetime import datetime, timezone, timedelta
    from app.models.account_reactivation_otp import AccountReactivationOTP
    from app.services.email_service import send_account_reactivation_otp_email

    email_clean = str(payload.email).strip().lower()
    result = await db.execute(select(User).where(User.email == email_clean))
    user = result.scalar_one_or_none()

    if not user or (not user.is_banned and (user.failed_login_attempts or 0) < 4):
        # Generic response prevents account status & existence enumeration
        return {"message": "If an eligible account exists, a 6-digit reactivation verification code has been sent to your email."}

    # Generate 6-digit numeric OTP
    otp_code = "".join(secrets.choice("0123456789") for _ in range(6))

    # Invalidate prior unused OTPs
    prior_otps = await db.execute(
        select(AccountReactivationOTP).where(
            AccountReactivationOTP.email == email_clean,
            AccountReactivationOTP.is_used == False,
        )
    )
    for prior in prior_otps.scalars().all():
        prior.is_used = True

    # 10 minute expiration
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=10)
    otp_entry = AccountReactivationOTP(
        id=uuid.uuid4(),
        email=email_clean,
        otp=otp_code,
        expires_at=expires_at,
        is_used=False,
    )
    db.add(otp_entry)
    await db.commit()

    # Dispatch email in background
    background_tasks.add_task(
        send_account_reactivation_otp_email,
        email_clean,
        otp_code,
        user.full_name,
    )

    return {"message": "If an eligible account exists, a 6-digit reactivation verification code has been sent to your email."}


# ── POST /auth/verify-reactivation-otp ─────────────────────────
class VerifyReactivationOtpPayload(BaseModel):
    email: EmailStr
    otp: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")
    message: str | None = Field(None, max_length=1000)


@router.post("/verify-reactivation-otp", status_code=status.HTTP_200_OK)
async def verify_reactivation_otp(
    request: Request,
    payload: VerifyReactivationOtpPayload,
    db: DBSession,
):
    """Verify OTP and submit reactivation request to Admin."""
    await check_auth_rate_limit(request, payload.email)
    from datetime import datetime, timezone
    from app.models.account_reactivation_otp import AccountReactivationOTP

    email_clean = str(payload.email).strip().lower()
    result = await db.execute(
        select(AccountReactivationOTP)
        .where(
            AccountReactivationOTP.email == email_clean,
            AccountReactivationOTP.otp == payload.otp.strip(),
            AccountReactivationOTP.is_used == False,
        )
        .order_by(AccountReactivationOTP.created_at.desc())
        .with_for_update()
    )
    otp_record = result.scalars().first()

    if not otp_record or not otp_record.is_valid():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired verification code. Please request a new one.",
        )

    # Find user
    user_result = await db.execute(select(User).where(User.email == email_clean))
    user = user_result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")

    # Mark OTP used and set reactivation request on user
    otp_record.is_used = True
    user.reactivation_requested = True
    user.reactivation_requested_at = datetime.now(timezone.utc)
    if payload.message:
        user.reactivation_message = payload.message

    await db.commit()

    return {
        "success": True,
        "message": "Your identity has been verified and your reactivation request has been sent to the Admin. You will receive an email with your credentials once approved.",
    }


async def _fetch_full_user(user_id, db: DBSession) -> User:
    from sqlalchemy.orm import selectinload, joinedload
    result = await db.execute(
        select(User)
        .options(
            joinedload(User.vendor_profile),
            joinedload(User.customer_profile),
            joinedload(User.broker_profile),
            selectinload(User.subscriptions).joinedload(Subscription.plan),
        )
        .where(User.id == user_id)
    )
    return result.scalar_one()


# ── GET /auth/me ───────────────────────────────────────────────
@router.get("/me", response_model=UserResponse)
@limiter.limit(settings.RATE_LIMIT_AUTHENTICATED, key_func=get_authenticated_user_key)
async def get_me(request: Request, current_user: CurrentUser, db: DBSession):
    """Return the authenticated user's full profile."""
    return await _fetch_full_user(current_user.id, db)


# ── POST /auth/forgot-password ─────────────────────────────────
@router.post("/forgot-password", status_code=status.HTTP_200_OK)
async def forgot_password(
    request: Request,
    payload: ForgotPasswordRequest,
    background_tasks: BackgroundTasks,
    db: DBSession,
):
    """Generate and email a 6-digit OTP for password reset."""
    await check_auth_rate_limit(request, payload.email)
    email_clean = str(payload.email).strip().lower()
    result = await db.execute(select(User).where(User.email == email_clean))
    user = result.scalar_one_or_none()

    if user:
        import secrets
        from datetime import datetime, timezone, timedelta
        from app.models.password_reset_otp import PasswordResetOTP
        from app.services.email_service import send_password_reset_otp_email

        # Generate a secure 6-digit numeric OTP
        otp_code = "".join(secrets.choice("0123456789") for _ in range(6))

        # Invalidate any prior unused OTPs for this email
        prior_otps = await db.execute(
            select(PasswordResetOTP).where(
                PasswordResetOTP.email == email_clean,
                PasswordResetOTP.is_used == False,
            )
        )
        for prior in prior_otps.scalars().all():
            prior.is_used = True

        # Store new OTP valid for 10 minutes
        expires_at = datetime.now(timezone.utc) + timedelta(minutes=10)
        otp_entry = PasswordResetOTP(
            id=uuid.uuid4(),
            email=email_clean,
            otp=otp_code,
            expires_at=expires_at,
            is_used=False,
        )
        db.add(otp_entry)
        await db.commit()

        # Send OTP email
        background_tasks.add_task(
            send_password_reset_otp_email,
            email_clean,
            otp_code,
            user.full_name,
        )

    # Always return 200 to prevent email enumeration
    return {"message": "If an account exists, a 6-digit verification code has been sent to your email."}


# ── POST /auth/verify-reset-otp ────────────────────────────────
@router.post("/verify-reset-otp", status_code=status.HTTP_200_OK)
async def verify_reset_otp(
    request: Request,
    payload: VerifyOtpRequest,
    db: DBSession,
):
    """Verify if OTP is valid and not expired."""
    await check_auth_rate_limit(request, payload.email)
    from app.models.password_reset_otp import PasswordResetOTP
    email_clean = str(payload.email).strip().lower()
    result = await db.execute(
        select(PasswordResetOTP)
        .where(
            PasswordResetOTP.email == email_clean,
            PasswordResetOTP.otp == payload.otp.strip(),
            PasswordResetOTP.is_used == False,
        )
        .order_by(PasswordResetOTP.created_at.desc())
    )
    otp_record = result.scalar_one_or_none()

    if not otp_record or not otp_record.is_valid():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired verification code. Please request a new one.",
        )

    return {"valid": True, "message": "Verification code is valid."}


# ── POST /auth/reset-password ──────────────────────────────────
@router.post("/reset-password", status_code=status.HTTP_200_OK)
async def reset_password(
    request: Request,
    payload: ResetPasswordRequest,
    background_tasks: BackgroundTasks,
    db: DBSession,
):
    """Verify OTP and reset user's password in Supabase Auth & database."""
    await check_auth_rate_limit(request, payload.email)
    import re
    from app.models.password_reset_otp import PasswordResetOTP
    from app.services.email_service import send_password_changed_email
    email_clean = str(payload.email).strip().lower()

    # 1. Validate password rules
    if payload.confirm_password and payload.new_password != payload.confirm_password:
        raise HTTPException(status_code=400, detail="Passwords do not match.")
    if len(payload.new_password) < 8:
        raise HTTPException(status_code=400, detail="Password must be at least 8 characters.")
    if not re.search(r"[A-Z]", payload.new_password):
        raise HTTPException(status_code=400, detail="Password must contain at least one uppercase letter.")
    if not re.search(r"[a-z]", payload.new_password):
        raise HTTPException(status_code=400, detail="Password must contain at least one lowercase letter.")
    if not re.search(r"[0-9]", payload.new_password):
        raise HTTPException(status_code=400, detail="Password must contain at least one number.")

    # 2. Check and validate OTP with pessimistic database lock to prevent concurrency race conditions
    result = await db.execute(
        select(PasswordResetOTP)
        .where(
            PasswordResetOTP.email == email_clean,
            PasswordResetOTP.otp == payload.otp.strip(),
            PasswordResetOTP.is_used == False,
        )
        .order_by(PasswordResetOTP.created_at.desc())
        .with_for_update()
    )
    otp_record = result.scalars().first()

    if not otp_record or not otp_record.is_valid():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired verification code. Please request a new one.",
        )

    # Invalidate OTP within active transaction immediately
    otp_record.is_used = True

    # 3. Find User
    user_result = await db.execute(select(User).where(User.email == email_clean))
    user = user_result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")

    # 4. Update in Supabase Auth
    from app.services.auth_sync import sync_supabase_user_password
    supabase = get_supabase()
    try:
        auth_uid, was_created = sync_supabase_user_password(
            supabase,
            user.email,
            payload.new_password,
            current_auth_uid=user.auth_uid,
            must_change_password=False,
        )
        user.auth_uid = auth_uid
    except Exception as e:
        _raise_if_rejected_password(e)
        logger.error(f"Supabase password reset failed for {user.email}: {e}")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Authentication service temporarily unavailable. Please try again.",
        )

    # 5. Mark OTP as used, clear must_change_password & temp_password_expires_at
    otp_record.is_used = True
    user.must_change_password = False
    user.temp_password_expires_at = None
    user.failed_login_attempts = 0
    user_email = user.email
    user_full_name = user.full_name

    try:
        await db.commit()
    except Exception as commit_err:
        await db.rollback()
        if was_created:
            try:
                supabase.auth.admin.delete_user(str(auth_uid))
            except Exception as cleanup_err:
                logger.warning("Failed to clean up orphan Supabase user %s: %s", auth_uid, cleanup_err)
        logger.error("Commit failed during password reset for %s: %s", user_email, commit_err)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to update password. Please try again.",
        )

    if user_email:
        background_tasks.add_task(
            send_password_changed_email,
            user_email,
            user_full_name,
        )

    return {"message": "Password reset successfully. You can now log in with your new password."}


# ── PUT /auth/me ───────────────────────────────────────────────
@router.put("/me", response_model=UserResponse)
@limiter.limit(settings.RATE_LIMIT_AUTHENTICATED, key_func=get_authenticated_user_key)
async def update_me(
    request: Request,
    payload: UpdateUserPreferencesRequest,
    current_user: CurrentUser,
    db: DBSession,
):
    """Update user display preferences and basic info."""
    if payload.full_name is not None:
        current_user.full_name = payload.full_name
    if payload.phone is not None:
        current_user.phone = payload.phone
    if payload.dark_mode_preference is not None:
        current_user.dark_mode_preference = payload.dark_mode_preference
    if payload.text_size_preference is not None:
        current_user.text_size_preference = payload.text_size_preference
    await db.commit()
    await db.refresh(current_user)
    return current_user


async def _reconcile_company_affiliation(
    db: DBSession,
    current_user: User,
    gstin_val: Optional[str],
    pan_val: Optional[str],
    company_name: Optional[str],
    city: Optional[str],
    state: Optional[str],
    _retry_count: int = 0,
) -> None:
    """Reconcile User.company_id and approval flags when GSTIN/PAN changes, preventing silent listing transfers."""
    from app.services.gst_service import extract_gstin_and_pan, normalize_identifier
    from app.services.notification_service import create_notification, NotificationType

    raw_tax = gstin_val or pan_val
    if not raw_tax:
        return

    norm_gstin = normalize_identifier(gstin_val) if gstin_val else None
    norm_pan = normalize_identifier(pan_val) if pan_val else None
    if norm_gstin and not norm_pan and len(norm_gstin) == 15:
        try:
            _, norm_pan = extract_gstin_and_pan(norm_gstin)
        except ValueError:
            norm_pan = norm_gstin[2:12]

    conds = []
    if norm_gstin:
        conds.append(Company.gstin == norm_gstin)
    if norm_pan:
        conds.append(Company.pan == norm_pan)
    if not conds:
        return

    comp_stmt = select(Company).where(or_(*conds))
    if norm_gstin:
        comp_stmt = comp_stmt.order_by(case((Company.gstin == norm_gstin, 0), else_=1))
    else:
        comp_stmt = comp_stmt.order_by(Company.created_at.asc())
    comp_res = await db.execute(comp_stmt.limit(1))
    matched_company = comp_res.scalar_one_or_none()

    if matched_company:
        if current_user.company_id == matched_company.id:
            if getattr(current_user, "is_company_primary", False):
                if (norm_gstin and not matched_company.gstin) or (norm_pan and not matched_company.pan):
                    try:
                        async with db.begin_nested():
                            if norm_gstin and not matched_company.gstin:
                                matched_company.gstin = norm_gstin
                            if norm_pan and not matched_company.pan:
                                matched_company.pan = norm_pan
                            await db.flush()
                    except IntegrityError:
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail="GSTIN or PAN conflicts with another company.",
                        )
            return
        if current_user.company_id is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot switch company affiliation after joining a company.",
            )
        has_listings = (
            await db.execute(
                select(Machine.id)
                .where(Machine.vendor_id == current_user.id, Machine.status != MachineStatus.deleted)
                .limit(1)
            )
        ).scalar_one_or_none()
        if has_listings:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot link an existing company's GSTIN/PAN while holding existing equipment listings.",
            )

        primary_res = await db.execute(
            select(User)
            .where(User.company_id == matched_company.id, User.is_company_primary == True)
            .order_by(User.created_at.asc())
            .limit(1)
        )
        primary_user = primary_res.scalar_one_or_none()
        current_user.company_id = matched_company.id
        if primary_user is not None and primary_user.id != current_user.id:
            current_user.is_company_primary = False
            current_user.company_approved = False
            try:
                async with db.begin_nested():
                    await create_notification(
                        db,
                        user_id=primary_user.id,
                        type=NotificationType.system,
                        title=f"Team Approval Needed: {current_user.full_name}",
                        body=f"{current_user.full_name} ({current_user.email}) linked your company GSTIN and needs your approval to post or edit listings.",
                        link="/dashboard/vendor/listings",
                    )
            except Exception as notify_err:
                logger.warning(f"Failed to notify primary user during profile GSTIN update: {notify_err}")
        else:
            current_user.is_company_primary = True
            current_user.company_approved = True
        return

    # No existing company matched this GSTIN/PAN
    if current_user.company_id is not None:
        own_comp = (await db.execute(select(Company).where(Company.id == current_user.company_id))).scalar_one_or_none()
        if own_comp:
            if not getattr(current_user, "is_company_primary", False):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Only the Primary User can update the company's GSTIN or PAN.",
                )
            if norm_gstin and own_comp.gstin != norm_gstin:
                own_comp.gstin = norm_gstin
            if norm_pan and own_comp.pan != norm_pan:
                own_comp.pan = norm_pan
            try:
                await db.flush()
            except IntegrityError:
                raise HTTPException(status_code=400, detail="GSTIN or PAN conflicts with another company.")
        return

    try:
        async with db.begin_nested():
            new_company = Company(
                id=uuid.uuid4(),
                name=company_name or current_user.full_name,
                gstin=norm_gstin,
                pan=norm_pan,
                city=city,
                state=state,
            )
            db.add(new_company)
            await db.flush()
            current_user.company_id = new_company.id
            current_user.is_company_primary = True
            current_user.company_approved = True
    except IntegrityError:
        if _retry_count >= 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Company affiliation conflict for the provided GSTIN or PAN.",
            )
        # Concurrent create race — allow a single bounded retry
        await _reconcile_company_affiliation(
            db, current_user, norm_gstin, norm_pan, company_name, city, state, _retry_count=_retry_count + 1
        )


# ── PUT /auth/me/vendor-profile ────────────────────────────────
@router.put("/me/vendor-profile", response_model=UserResponse)
@limiter.limit(settings.RATE_LIMIT_AUTHENTICATED, key_func=get_authenticated_user_key)
async def update_vendor_profile(
    request: Request,
    payload: UpdateVendorProfileRequest,
    current_user: CurrentUser,
    db: DBSession,
):
    """Update vendor profile fields."""
    if current_user.role != UserRole.vendor:
        raise HTTPException(status_code=403, detail="Vendor access required")

    result = await db.execute(
        select(VendorProfile).where(VendorProfile.user_id == current_user.id)
    )
    profile = result.scalar_one_or_none()
    if not profile:
        raise HTTPException(status_code=404, detail="Vendor profile not found")

    updates = payload.model_dump(exclude_none=True)
    if "gstin" in updates or "pan" in updates:
        await _reconcile_company_affiliation(
            db=db,
            current_user=current_user,
            gstin_val=updates.get("gstin") if "gstin" in updates else profile.gstin,
            pan_val=updates.get("pan") if "pan" in updates else profile.pan,
            company_name=updates.get("company_name") or profile.company_name,
            city=updates.get("city") or profile.city,
            state=updates.get("state") or profile.state,
        )

    for field, value in updates.items():
        setattr(profile, field, value)

    await db.commit()
    return await _fetch_full_user(current_user.id, db)


# ── PUT /auth/me/broker-profile ───────────────────────────────
@router.put("/me/broker-profile", response_model=UserResponse)
@limiter.limit(settings.RATE_LIMIT_AUTHENTICATED, key_func=get_authenticated_user_key)
async def update_broker_profile(
    request: Request,
    payload: UpdateBrokerProfileRequest,
    current_user: CurrentUser,
    db: DBSession,
):
    """Update broker profile fields."""
    if current_user.role != UserRole.broker:
        raise HTTPException(status_code=403, detail="Broker access required")

    result = await db.execute(
        select(BrokerProfile).where(BrokerProfile.user_id == current_user.id)
    )
    profile = result.scalar_one_or_none()
    if not profile:
        raise HTTPException(status_code=404, detail="Broker profile not found")

    updates = payload.model_dump(exclude_none=True)
    if "gstin" in updates or "pan" in updates:
        await _reconcile_company_affiliation(
            db=db,
            current_user=current_user,
            gstin_val=updates.get("gstin") if "gstin" in updates else profile.gstin,
            pan_val=updates.get("pan") if "pan" in updates else profile.pan,
            company_name=updates.get("company_name") or profile.company_name,
            city=updates.get("city") or profile.city,
            state=updates.get("state") or profile.state,
        )

    for field, value in updates.items():
        setattr(profile, field, value)

    await db.commit()
    return await _fetch_full_user(current_user.id, db)


# ── PUT /auth/me/customer-profile ─────────────────────────────
@router.put("/me/customer-profile", response_model=UserResponse)
@limiter.limit(settings.RATE_LIMIT_AUTHENTICATED, key_func=get_authenticated_user_key)
async def update_customer_profile(
    request: Request,
    payload: UpdateCustomerProfileRequest,
    current_user: CurrentUser,
    db: DBSession,
):
    """Update customer profile fields."""
    if current_user.role != UserRole.customer:
        raise HTTPException(status_code=403, detail="Customer access required")

    result = await db.execute(
        select(CustomerProfile).where(CustomerProfile.user_id == current_user.id)
    )
    profile = result.scalar_one_or_none()
    if not profile:
        raise HTTPException(status_code=404, detail="Customer profile not found")

    for field, value in payload.model_dump(exclude_none=True).items():
        setattr(profile, field, value)

    await db.commit()
    return await _fetch_full_user(current_user.id, db)


