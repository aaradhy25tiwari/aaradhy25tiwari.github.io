"""
Account Requests Router — Gated registration & admin approval queue
"""
import uuid
import secrets
import string
import re
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, BackgroundTasks, Query, status, Request
from pydantic import BaseModel, EmailStr
from sqlalchemy import select, func, or_

from app.deps import AdminUser, DBSession
from app.models.account_request import AccountRequest, AccountRequestStatus
from app.models.user import User, Company, UserRole, VendorProfile, CustomerProfile, BrokerProfile
from app.models.subscription import Subscription, SubscriptionPlan
from app.config import settings
from app.services.gst_service import extract_gstin_and_pan, fetch_gst_details, normalize_identifier
from app.services.notification_service import create_notification, NotificationType
from app.services.email_service import (
    send_account_request_received_email,
    send_account_approved_email,
    send_account_rejected_email,
    send_account_already_exists_email,
    send_account_request_pending_reminder_email,
    send_admin_account_request_alert_email,
)
from app.core.rate_limiter import limiter, check_auth_rate_limit, get_authenticated_user_key
from typing import Any, Literal, Optional

router = APIRouter()



from pydantic import BaseModel, EmailStr, Field, field_validator
import logging

logger = logging.getLogger(__name__)

# ── Pydantic schemas ───────────────────────────────────────────

class AccountRequestCreate(BaseModel):
    full_name: str = Field(min_length=2, max_length=150)
    email: EmailStr
    phone: str | None = None
    role: Literal["customer", "vendor", "broker"] = "customer"
    company_name: str | None = Field(None, min_length=2, max_length=200)
    city: str | None = Field(None, min_length=2, max_length=100)
    gstin_pan: str | None = Field(None, max_length=30)
    message: str | None = Field(None, max_length=1000)

    @field_validator("full_name", mode="before")
    @classmethod
    def validate_full_name_chars(cls, v: Any) -> str:
        if not isinstance(v, str):
            raise ValueError("Input should be a valid string.")
        name = v.strip()
        if len(name) < 2 or len(name) > 150:
            raise ValueError("Full name must be between 2 and 150 characters.")
        if not re.match(r"^[a-zA-Z\s\.\'-]+$", name):
            raise ValueError("Full name may only contain letters, spaces, periods, hyphens, and apostrophes.")
        return name

    @field_validator("phone", mode="before")
    @classmethod
    def normalize_and_validate_phone(cls, v: Any) -> Optional[str]:
        if v is None:
            return None
        if not isinstance(v, str):
            raise ValueError("Input should be a valid string.")
        cleaned = re.sub(r"[\s\-()]+", "", v.strip())
        if not cleaned:
            return None
        if not re.match(r"^\+?[1-9]\d{9,14}$", cleaned):
            raise ValueError(
                "Enter a valid phone number (10–15 digits with optional leading +country code, e.g. +919876543210)."
            )
        return cleaned

    @field_validator("gstin_pan", mode="before")
    @classmethod
    def validate_gstin_pan_format(cls, v: Any) -> Optional[str]:
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        cleaned = normalize_identifier(str(v))
        if not cleaned:
            return None
        gstin, pan = extract_gstin_and_pan(cleaned)
        return gstin or pan


class RejectPayload(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


class ApproveAccountRequestPayload(BaseModel):
    temp_password: str | None = Field(None, min_length=8, max_length=128)

    @field_validator("temp_password", mode="before")
    @classmethod
    def normalize_temp_password(cls, v: Any) -> Any:
        if isinstance(v, str) and not v.strip():
            return None
        return v


def validate_temporary_password(password: str) -> str:
    """Validate that a manually provided temporary password satisfies system requirements."""
    pwd = (password or "").strip()
    if len(pwd) < 8:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Temporary password must be at least 8 characters long.",
        )
    if not re.search(r"[A-Z]", pwd):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Temporary password must contain at least one uppercase letter.",
        )
    if not re.search(r"[a-z]", pwd):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Temporary password must contain at least one lowercase letter.",
        )
    if not re.search(r"[0-9]", pwd):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Temporary password must contain at least one number.",
        )
    return pwd


class AccountRequestOut(BaseModel):
    id: str
    full_name: str
    email: str
    phone: str | None
    role: str
    company_name: str | None
    city: str | None
    gstin_pan: str | None
    message: str | None
    status: str
    rejection_reason: str | None
    company_exists: bool = False
    created_at: datetime

    model_config = {"from_attributes": True}


class AccountRequestListResponse(BaseModel):
    items: list[AccountRequestOut]
    total: int
    page: int
    per_page: int
    total_pages: int


def _gen_temp_password(length: int = 12) -> str:
    """Generate a compliant temporary password: uppercase, lowercase, digits, and special characters."""
    specials = "@#$!%*?"
    digits = string.digits
    uppers = string.ascii_uppercase.replace("O", "").replace("I", "")
    lowers = string.ascii_lowercase.replace("l", "").replace("o", "")
    
    while True:
        parts = [
            secrets.choice(uppers),
            secrets.choice(uppers),
            secrets.choice(lowers),
            secrets.choice(lowers),
            secrets.choice(digits),
            secrets.choice(digits),
            secrets.choice(specials),
            secrets.choice(specials),
        ]
        all_chars = uppers + lowers + digits + specials
        remaining = length - len(parts)
        for _ in range(max(0, remaining)):
            parts.append(secrets.choice(all_chars))
        
        secrets.SystemRandom().shuffle(parts)
        pwd = "".join(parts)
        
        if (any(c.isupper() for c in pwd)
                and any(c.islower() for c in pwd)
                and any(c.isdigit() for c in pwd)
                and any(c in specials for c in pwd)):
            return pwd


def get_supabase():
    from supabase import create_client
    return create_client(settings.SUPABASE_URL, settings.SUPABASE_SERVICE_ROLE_KEY)


async def _check_gstin_pan_exists_in_db(db: DBSession, gstin: Optional[str], pan: Optional[str], exclude_req_id=None) -> bool:
    """Return True if any existing Company, Profile, or active/pending AccountRequest matches GSTIN or PAN."""
    if not gstin and not pan:
        return False

    conds_company = []
    if gstin:
        conds_company.append(Company.gstin == gstin)
    if pan:
        conds_company.append(Company.pan == pan)
    if conds_company:
        res = await db.execute(select(Company.id).where(or_(*conds_company)).limit(1))
        if res.scalar_one_or_none():
            return True

    conds_vp = []
    if gstin:
        conds_vp.append(VendorProfile.gstin == gstin)
    if pan:
        conds_vp.append(VendorProfile.pan == pan)
    if conds_vp:
        res = await db.execute(select(VendorProfile.id).where(or_(*conds_vp)).limit(1))
        if res.scalar_one_or_none():
            return True

    conds_bp = []
    if gstin:
        conds_bp.append(BrokerProfile.gstin == gstin)
    if pan:
        conds_bp.append(BrokerProfile.pan == pan)
    if conds_bp:
        res = await db.execute(select(BrokerProfile.id).where(or_(*conds_bp)).limit(1))
        if res.scalar_one_or_none():
            return True

    req_conds = []
    if gstin:
        req_conds.append(func.upper(AccountRequest.gstin_pan) == gstin)
    if pan:
        req_conds.append(func.upper(AccountRequest.gstin_pan) == pan)
        req_conds.append(func.upper(AccountRequest.gstin_pan).like(f"__{pan}___"))
    if req_conds:
        stmt = select(AccountRequest.id).where(
            AccountRequest.status.in_([AccountRequestStatus.approved, AccountRequestStatus.pending]),
            or_(*req_conds),
        )
        if exclude_req_id is not None:
            stmt = stmt.where(AccountRequest.id != exclude_req_id)
        res = await db.execute(stmt.limit(1))
        if res.scalar_one_or_none():
            return True

    return False


# ── GET /account-requests/check-company  (PUBLIC — rate-limited) ──
@router.get("/check-company")
@limiter.limit("30/minute")
async def check_company_exists(
    request: Request,
    db: DBSession,
    gstin_pan: str = Query(..., min_length=10, max_length=30),
):
    """Check whether a company with this GSTIN/PAN already has registered/pending users."""
    cleaned = normalize_identifier(gstin_pan)
    if not cleaned:
        return {"valid": False, "exists": False, "message": None}

    try:
        gstin, pan = extract_gstin_and_pan(cleaned)
    except ValueError:
        return {"valid": False, "exists": False, "message": None}

    exists = await _check_gstin_pan_exists_in_db(db, gstin, pan)
    return {
        "valid": True,
        "exists": exists,
        "message": (
            "Users are already registered from this company; you will be added as an additional user"
            if exists
            else None
        ),
    }


# ── GET /account-requests/admin/verify-gst/{gstin} ─────────────
@router.get("/admin/verify-gst/{gstin}")
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def admin_verify_gst(
    request: Request,
    gstin: str,
    admin: AdminUser,
):
    """On-demand GST portal verification lookup triggered by Admin during approval/review."""
    try:
        details = await fetch_gst_details(gstin)
        return details
    except ValueError as ve:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(ve))
    except Exception as exc:
        logger.error(f"GST verification failed for {gstin}: {exc}")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to query GST verification provider. Please try again.",
        )


# ── POST /account-requests  (PUBLIC — no auth required) ────────
@router.post("", status_code=status.HTTP_201_CREATED)
async def submit_account_request(
    request: Request,
    payload: AccountRequestCreate,
    background_tasks: BackgroundTasks,
    db: DBSession,
):
    """Submit a new account request for admin review. Applies exponential backoff rate limiting."""
    await check_auth_rate_limit(request, payload.email)
    # Check for duplicate email in requests or existing users
    existing_req = await db.execute(
        select(AccountRequest).where(AccountRequest.email == payload.email)
    )
    existing_user = await db.execute(
        select(User).where(User.email == payload.email)
    )
    req_row = existing_req.scalar_one_or_none()
    user_row = existing_user.scalar_one_or_none()
    if user_row:
        # Notify user that their account is already active
        background_tasks.add_task(
            send_account_already_exists_email, payload.email, payload.full_name
        )
        return {"message": "Your request has been received. If eligible, you will receive an email update shortly."}
    if req_row:
        if req_row.status == AccountRequestStatus.rejected:
            background_tasks.add_task(
                send_account_rejected_email,
                req_row.email,
                req_row.full_name,
                req_row.rejection_reason
                or f"Your prior application was not approved. Please contact {settings.INFO_EMAIL} for assistance.",
            )
        elif req_row.status == AccountRequestStatus.approved:
            background_tasks.add_task(
                send_account_already_exists_email, payload.email, payload.full_name
            )
        else:
            # Notify user that their previous request is pending review
            background_tasks.add_task(
                send_account_request_pending_reminder_email, payload.email, payload.full_name
            )
        return {"message": "Your request has been received. If eligible, you will receive an email update shortly."}

    req = AccountRequest(
        id=uuid.uuid4(),
        full_name=payload.full_name,
        email=payload.email,
        phone=payload.phone,
        role=payload.role,
        company_name=payload.company_name,
        city=payload.city,
        gstin_pan=payload.gstin_pan,
        message=payload.message,
        status=AccountRequestStatus.pending,
    )
    db.add(req)
    await db.commit()

    # Send applicant confirmation email + admin notification to info@infraquip.in
    background_tasks.add_task(
        send_account_request_received_email, payload.email, payload.full_name
    )
    background_tasks.add_task(
        send_admin_account_request_alert_email,
        payload.full_name,
        payload.email,
        payload.phone,
        payload.role,
        payload.company_name,
        payload.city,
        payload.gstin_pan,
    )

    return {"message": "Your request has been received. If eligible, you will receive an email update shortly."}


# ── GET /admin/account-requests ────────────────────────────────
@router.get("/admin", response_model=AccountRequestListResponse)
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def list_account_requests(
    request: Request,
    admin: AdminUser,
    db: DBSession,
    status_filter: str | None = Query(None, alias="status"),
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=50),
):

    """List account requests. Admin only."""
    q = select(AccountRequest).order_by(AccountRequest.created_at.desc())
    count_q = select(func.count()).select_from(AccountRequest)

    if status_filter:
        try:
            status_enum = AccountRequestStatus(status_filter)
            q = q.where(AccountRequest.status == status_enum)
            count_q = count_q.where(AccountRequest.status == status_enum)
        except ValueError:
            pass

    total = (await db.execute(count_q)).scalar() or 0
    results = await db.execute(q.offset((page - 1) * per_page).limit(per_page))
    items = results.scalars().all()

    out_items = []
    for r in items:
        company_exists = False
        if r.status == AccountRequestStatus.pending and r.gstin_pan:
            try:
                g_val, p_val = extract_gstin_and_pan(r.gstin_pan)
                company_exists = await _check_gstin_pan_exists_in_db(db, g_val, p_val, exclude_req_id=r.id)
            except ValueError:
                company_exists = False
        out_items.append(
            AccountRequestOut(
                id=str(r.id),
                full_name=r.full_name,
                email=r.email,
                phone=r.phone,
                role=r.role,
                company_name=r.company_name,
                city=r.city,
                gstin_pan=r.gstin_pan,
                message=r.message,
                status=r.status.value if hasattr(r.status, "value") else r.status,
                rejection_reason=r.rejection_reason,
                company_exists=company_exists,
                created_at=r.created_at,
            )
        )

    return AccountRequestListResponse(
        items=out_items,
        total=total,
        page=page,
        per_page=per_page,
        total_pages=max(1, -(-total // per_page)),
    )


# ── POST /admin/account-requests/{id}/approve ──────────────────
@router.post("/admin/{request_id}/approve", status_code=status.HTTP_200_OK)
async def approve_account_request(
    request_id: str,
    admin: AdminUser,
    background_tasks: BackgroundTasks,
    db: DBSession,
    payload: ApproveAccountRequestPayload | None = None,
):
    """Approve a request: create Supabase user + app user with temp credentials."""
    result = await db.execute(
        select(AccountRequest).where(AccountRequest.id == uuid.UUID(request_id))
    )
    req = result.scalar_one_or_none()
    if not req:
        raise HTTPException(status_code=404, detail="Request not found.")
    if req.status != AccountRequestStatus.pending:
        raise HTTPException(status_code=400, detail=f"Request is already {req.status.value}.")

    # Check not already a user
    existing = await db.execute(select(User).where(User.email == req.email))
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=409, detail="A user with this email already exists.")

    # Determine temporary password: use custom if supplied, otherwise auto-generate
    if payload and payload.temp_password and payload.temp_password.strip():
        temp_password = validate_temporary_password(payload.temp_password)
    else:
        temp_password = _gen_temp_password()

    # Create or reconcile Supabase Auth user
    from app.services.auth_sync import sync_supabase_user_password
    supabase = get_supabase()
    try:
        auth_uid, was_created = sync_supabase_user_password(
            supabase,
            req.email,
            temp_password,
            current_auth_uid=req.supabase_user_id,
            must_change_password=True,
        )
    except Exception as e:
        logger.error(f"Supabase user creation failed for account request {req.email}: {e}")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to provision user credentials with authentication provider. Please try again.",
        )
    role_enum = {
        "vendor": UserRole.vendor,
        "broker": UserRole.broker,
    }.get(req.role, UserRole.customer)

    # Determine free plan
    plan_code = {
        UserRole.vendor: "vendor_free",
        UserRole.broker: "broker_free",
    }.get(role_enum, "customer_free")
    plan_result = await db.execute(
        select(SubscriptionPlan).where(SubscriptionPlan.plan_code == plan_code)
    )
    free_plan = plan_result.scalar_one_or_none()

    from datetime import timedelta
    from sqlalchemy.exc import IntegrityError
    expires_at = datetime.now(timezone.utc) + timedelta(hours=24)

    # Extract normalized GSTIN & PAN and group under shared Company entity
    gstin_val: Optional[str] = None
    pan_val: Optional[str] = None
    if req.gstin_pan:
        try:
            gstin_val, pan_val = extract_gstin_and_pan(req.gstin_pan)
        except ValueError:
            cleaned_tax = normalize_identifier(req.gstin_pan)
            if cleaned_tax and len(cleaned_tax) == 15:
                gstin_val = cleaned_tax
                pan_val = cleaned_tax[2:12]
            elif cleaned_tax and len(cleaned_tax) == 10:
                pan_val = cleaned_tax

    company_id = None
    is_company_primary = True
    company_approved = True
    primary_company_user = None
    if gstin_val or pan_val:
        comp_conds = []
        if gstin_val:
            comp_conds.append(Company.gstin == gstin_val)
        if pan_val:
            comp_conds.append(Company.pan == pan_val)
        comp_res = await db.execute(select(Company).where(or_(*comp_conds)).limit(1))
        company = comp_res.scalar_one_or_none()
        if not company:
            try:
                async with db.begin_nested():
                    company = Company(
                        id=uuid.uuid4(),
                        name=req.company_name or req.full_name,
                        gstin=gstin_val,
                        pan=pan_val,
                        city=req.city,
                    )
                    db.add(company)
                    await db.flush()
            except IntegrityError:
                comp_res = await db.execute(select(Company).where(or_(*comp_conds)).limit(1))
                company = comp_res.scalar_one_or_none()
        if company:
            company_id = company.id
            if gstin_val and not company.gstin:
                company.gstin = gstin_val
            if pan_val and not company.pan:
                company.pan = pan_val
            primary_res = await db.execute(
                select(User)
                .where(User.company_id == company.id, User.is_company_primary == True)
                .order_by(User.created_at.asc())
                .limit(1)
            )
            primary_company_user = primary_res.scalar_one_or_none()
            if primary_company_user is not None:
                is_company_primary = False
                company_approved = False

    # Create app User row
    user = User(
        id=uuid.uuid4(),
        auth_uid=uuid.UUID(str(auth_uid)),
        company_id=company_id,
        is_company_primary=is_company_primary,
        company_approved=company_approved,
        email=req.email,
        full_name=req.full_name,
        phone=req.phone,
        role=role_enum,
        is_verified=False,           # Unverified until user performs their first login
        failed_login_attempts=0,
        must_change_password=True,   # Force password change on first login
        temp_password_expires_at=expires_at,  # Valid for 24 hours only
    )
    db.add(user)
    await db.flush()

    if primary_company_user is not None:
        try:
            async with db.begin_nested():
                await create_notification(
                    db,
                    user_id=primary_company_user.id,
                    type=NotificationType.system,
                    title=f"Team Approval Needed: {req.full_name}",
                    body=f"{req.full_name} ({req.email}) registered under your company GSTIN and needs your approval to post or edit listings.",
                    link="/dashboard/vendor/listings",
                )
        except Exception as notify_err:
            logger.warning(f"Failed to create team approval notification: {notify_err}")

    # Role-specific profile
    if role_enum == UserRole.vendor:
        profile = VendorProfile(
            user_id=user.id,
            company_name=req.company_name or req.full_name,
            city=req.city,
            gstin=gstin_val,
            pan=pan_val,
        )
        db.add(profile)
    elif role_enum == UserRole.broker:
        profile = BrokerProfile(
            user_id=user.id,
            company_name=req.company_name,
            city=req.city,
            gstin=gstin_val,
            pan=pan_val,
            description=req.message,
        )
        db.add(profile)
    else:
        profile = CustomerProfile(
            user_id=user.id,
            company_name=req.company_name,
            city=req.city,
        )
        db.add(profile)

    # Free subscription
    if free_plan:
        db.add(Subscription(user_id=user.id, plan_id=free_plan.id, status="active"))

    # Update request record
    req.status = AccountRequestStatus.approved
    req.supabase_user_id = uuid.UUID(str(auth_uid))
    req.reviewed_at = datetime.now(timezone.utc)
    req.reviewed_by = admin.id

    try:
        await db.commit()
    except Exception as commit_err:
        await db.rollback()
        if was_created:
            try:
                supabase.auth.admin.delete_user(str(auth_uid))
            except Exception as cleanup_err:
                logger.warning("Failed to clean up orphan Supabase user %s: %s", auth_uid, cleanup_err)
        logger.error("Commit failed approving account request for %s: %s", req.email, commit_err)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to commit account approval. Please try again.",
        )

    # Send approval email with temp credentials
    background_tasks.add_task(
        send_account_approved_email,
        req.email, req.full_name, req.role, temp_password
    )

    return {"message": f"Account approved for {req.email}. Credentials email sent."}


# ── POST /admin/account-requests/{id}/reject ───────────────────
@router.post("/admin/{request_id}/reject", status_code=status.HTTP_200_OK)
async def reject_account_request(
    request_id: str,
    payload: RejectPayload,
    admin: AdminUser,
    background_tasks: BackgroundTasks,
    db: DBSession,
):
    """Reject a request and notify applicant with reason."""
    result = await db.execute(
        select(AccountRequest).where(AccountRequest.id == uuid.UUID(request_id))
    )
    req = result.scalar_one_or_none()
    if not req:
        raise HTTPException(status_code=404, detail="Request not found.")
    if req.status != AccountRequestStatus.pending:
        raise HTTPException(status_code=400, detail=f"Request is already {req.status.value}.")

    req.status = AccountRequestStatus.rejected
    req.rejection_reason = payload.reason
    req.reviewed_at = datetime.now(timezone.utc)
    req.reviewed_by = admin.id
    await db.commit()

    background_tasks.add_task(
        send_account_rejected_email,
        req.email, req.full_name, payload.reason
    )

    return {"message": f"Request rejected. Notification sent to {req.email}."}


# ── GET /admin/account-requests/stats ──────────────────────────
@router.get("/admin/stats")
async def account_request_stats(admin: AdminUser, db: DBSession):
    """Quick count of pending requests (for badge in sidebar)."""
    pending = (await db.execute(
        select(func.count()).select_from(AccountRequest)
        .where(AccountRequest.status == AccountRequestStatus.pending)
    )).scalar() or 0
    return {"pending": pending}
