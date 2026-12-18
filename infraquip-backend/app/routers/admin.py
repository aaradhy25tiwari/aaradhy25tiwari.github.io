import uuid
import math
import logging
import re
import io
import csv
import asyncio
from typing import Optional, List, Dict, Any, Literal
from pydantic import BaseModel, EmailStr, Field, field_validator
from fastapi import APIRouter, HTTPException, BackgroundTasks, Query, Request, status, UploadFile, File
from sqlalchemy import select, func, case
from sqlalchemy.orm import selectinload, joinedload

from app.deps import AdminUser, DBSession
from app.models.machine import Machine, MachineStatus, MachineDocument, Category, SubCategory, EquipmentMasterCatalog
from app.models.user import User, UserRole, VendorProfile
from app.models.enquiry import Enquiry, EnquiryStatus
from app.models.analytics import PlatformAnalytics, Notification
from app.models.subscription import Subscription, SubscriptionStatus
from app.schemas.admin import (
    ReviewDecisionRequest, ReviewQueueResponse, ReviewQueueItem,
    AdminStatsResponse, AdminUserResponse, AdminUserListResponse,
)
from app.services.notification_service import (
    notify_listing_approved,
    notify_listing_rejected,
    create_notification,
    NotificationType,
)
from app.services.storage_service import get_signed_url
from app.services.email_service import (
    send_listing_approved_email,
    send_listing_rejected_email,
    send_account_reactivated_email,
    send_ownership_docs_requested_email,
)
from app.core.rate_limiter import limiter, get_authenticated_user_key
from app.config import settings
from app.routers.account_requests import _gen_temp_password, validate_temporary_password
from app.services.category_sync import ensure_categories_synced_for_names, sync_all_categories_from_master

logger = logging.getLogger(__name__)
router = APIRouter()


class AdminTempPasswordPayload(BaseModel):
    temp_password: Optional[str] = Field(None, min_length=8, max_length=128)

    @field_validator("temp_password", mode="before")
    @classmethod
    def normalize_temp_password(cls, v: Any) -> Any:
        if isinstance(v, str) and not v.strip():
            return None
        return v


async def _resolve_plate_url(plate_url: Optional[str]) -> Optional[str]:
    if not plate_url:
        return None
    if plate_url.startswith("http"):
        return plate_url
    try:
        return await asyncio.to_thread(get_signed_url, plate_url, 3600)
    except Exception as e:
        logger.warning(f"Failed to generate signed URL for serial plate {plate_url}: {e}")
        return None


async def _resolve_machine_docs(docs) -> List[dict]:
    out = []
    for d in docs or []:
        url = await asyncio.to_thread(get_signed_url, d.storage_path, 3600)
        out.append({
            "id": str(d.id),
            "doc_type": d.doc_type,
            "original_filename": d.original_filename,
            "url": url,
            "created_at": d.created_at.isoformat() if d.created_at else None,
        })
    return out


class OwnershipDocsRequestPayload(BaseModel):
    note: Optional[str] = Field(None, max_length=1000)


# ── GET /admin/review-queue ────────────────────────────────────
@router.get("/review-queue", response_model=ReviewQueueResponse)
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def get_review_queue(
    request: Request,
    current_user: AdminUser,
    db: DBSession,
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=50),
):
    """List all pending listings for admin review."""
    offset = (page - 1) * per_page
    result = await db.execute(
        select(Machine)
        .options(
            selectinload(Machine.images),
            selectinload(Machine.documents),
            joinedload(Machine.vendor),
            joinedload(Machine.category),
        )
        .where(Machine.status == MachineStatus.pending)
        .order_by(Machine.created_at.asc())
        .offset(offset).limit(per_page)
    )
    machines = result.scalars().all()
    total = (await db.execute(
        select(func.count(Machine.id)).where(Machine.status == MachineStatus.pending)
    )).scalar() or 0

    signed_plate_urls = await asyncio.gather(*[_resolve_plate_url(m.serial_plate_photo_url) for m in machines])
    docs_lists = await asyncio.gather(*[_resolve_machine_docs(m.documents) for m in machines])

    # Load conflicting active machines for duplicate-flagged listings
    conflict_ids = list({m.duplicate_of_machine_id for m in machines if getattr(m, "duplicate_of_machine_id", None)})
    conflict_map: Dict[uuid.UUID, dict] = {}
    if conflict_ids:
        c_res = await db.execute(
            select(Machine)
            .options(joinedload(Machine.vendor), selectinload(Machine.documents))
            .where(Machine.id.in_(conflict_ids))
        )
        for cm in c_res.scalars().all():
            cm_docs = await _resolve_machine_docs(cm.documents)
            conflict_map[cm.id] = {
                "id": str(cm.id),
                "slug": cm.slug,
                "title": cm.title,
                "status": cm.status.value if hasattr(cm.status, "value") else str(cm.status),
                "vendor_name": cm.vendor.full_name if cm.vendor else "Unknown",
                "vendor_email": cm.vendor.email if cm.vendor else None,
                "registration_number": cm.registration_number,
                "machine_serial_no": cm.machine_serial_no,
                "chassis_number": cm.chassis_number,
                "ownership_documents": cm_docs,
            }

    items = [
        ReviewQueueItem(
            id=str(m.id),
            slug=m.slug,
            title=m.title,
            make=m.make,
            model=m.model,
            vendor_name=m.vendor.full_name if m.vendor else "",
            vendor_email=m.vendor.email if m.vendor else None,
            city=m.city,
            state=m.state,
            submitted_at=m.created_at,
            created_at=m.created_at,
            primary_image=m.images[0].display_url if m.images else None,
            category_name=m.category.name if m.category else None,
            year_of_manufacture=m.year_of_manufacture,
            is_rto_registered=m.is_rto_registered,
            registration_number=m.registration_number,
            chassis_number=m.chassis_number,
            machine_serial_no=m.machine_serial_no,
            serial_plate_photo_url=signed_url,
            has_custom_terms=m.has_custom_terms,
            has_rental_terms=bool(m.rental_term_sheet),
            has_sale_terms=bool(m.sale_term_sheet),
            rental_term_sheet=m.rental_term_sheet,
            sale_term_sheet=m.sale_term_sheet,
            is_duplicate_flag=getattr(m, "is_duplicate_flag", False) or False,
            duplicate_of_machine_id=getattr(m, "duplicate_of_machine_id", None),
            duplicate_conflict=conflict_map.get(m.duplicate_of_machine_id) if getattr(m, "duplicate_of_machine_id", None) else None,
            ownership_docs_requested=getattr(m, "ownership_docs_requested", False) or False,
            ownership_docs_note=getattr(m, "ownership_docs_note", None),
            ownership_documents=docs_out,
        )
        for m, signed_url, docs_out in zip(machines, signed_plate_urls, docs_lists)
    ]

    return ReviewQueueResponse(
        results=items,
        total=total,
        page=page,
        per_page=per_page,
        total_pages=math.ceil(total / per_page) if total > 0 else 0,
    )


# ── POST /admin/review-queue/{listing_id}/request-ownership-docs
@router.post("/review-queue/{listing_id}/request-ownership-docs")
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def request_ownership_documents(
    request: Request,
    listing_id: str,
    payload: OwnershipDocsRequestPayload,
    background_tasks: BackgroundTasks,
    current_user: AdminUser,
    db: DBSession,
):
    """Request ownership verification documents from both conflicting listing parties."""
    result = await db.execute(
        select(Machine).options(joinedload(Machine.vendor)).where(Machine.id == uuid.UUID(listing_id))
    )
    machine = result.scalar_one_or_none()
    if not machine:
        raise HTTPException(status_code=404, detail="Listing not found")

    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    note_text = (payload.note or "").strip() or (
        "Please upload RC Book, purchase invoice, or written owner authorization letter to verify equipment ownership."
    )

    targets = [machine]
    if machine.duplicate_of_machine_id:
        conflict_res = await db.execute(
            select(Machine).options(joinedload(Machine.vendor)).where(Machine.id == machine.duplicate_of_machine_id)
        )
        conflict_machine = conflict_res.scalar_one_or_none()
        if conflict_machine:
            targets.append(conflict_machine)

    base_origin = settings.effective_frontend_url or (settings.ALLOWED_ORIGINS.split(",")[0].strip() if settings.ALLOWED_ORIGINS else "http://localhost:3000")
    dashboard_url = f"{base_origin}/dashboard/vendor/listings"

    notified_vendors = []
    for target in targets:
        target.ownership_docs_requested = True
        target.ownership_docs_requested_at = now
        target.ownership_docs_note = note_text

        ident_str = target.registration_number or target.machine_serial_no or target.chassis_number or target.title
        if target.vendor_id:
            try:
                await create_notification(
                    db,
                    user_id=target.vendor_id,
                    type=NotificationType.system,
                    title=f"Ownership Proof Required: {target.title}",
                    body=note_text[:200],
                    link="/dashboard/vendor/listings",
                )
            except Exception as e:
                logger.warning(f"Failed to notify vendor {target.vendor_id} for ownership docs: {e}")

        if target.vendor and target.vendor.email:
            background_tasks.add_task(
                send_ownership_docs_requested_email,
                target.vendor.email,
                target.vendor.full_name or "Vendor",
                target.title,
                ident_str,
                note_text,
                dashboard_url,
            )
            notified_vendors.append(target.vendor.email)

    await db.commit()
    return {
        "message": f"Ownership document request sent to {len(targets)} party/parties.",
        "notified_emails": notified_vendors,
    }


# ── POST /admin/review-queue/{listing_id} ─────────────────────
@router.post("/review-queue/{listing_id}")
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def review_listing(
    request: Request,
    listing_id: str,
    payload: ReviewDecisionRequest,
    background_tasks: BackgroundTasks,
    current_user: AdminUser,
    db: DBSession,
):
    """Approve or reject a listing."""
    result = await db.execute(
        select(Machine)
        .options(joinedload(Machine.vendor))
        .where(Machine.id == uuid.UUID(listing_id))
    )
    machine = result.scalar_one_or_none()
    if not machine:
        raise HTTPException(status_code=404, detail="Listing not found")

    # Explicitly ensure vendor is loaded before committing/detaching session
    vendor = machine.vendor
    if not vendor and machine.vendor_id:
        v_res = await db.execute(select(User).where(User.id == machine.vendor_id))
        vendor = v_res.scalar_one_or_none()

    vendor_email = vendor.email if vendor else None
    vendor_name = (vendor.full_name if vendor and vendor.full_name else "Vendor")
    machine_title = machine.title
    machine_slug = machine.slug
    vendor_id = machine.vendor_id

    from datetime import datetime, timezone, timedelta

    if payload.action == "approve":
        machine.status = MachineStatus.approved
        machine.availability = True
        machine.approved_at = datetime.now(timezone.utc)
        machine.expires_at = datetime.now(timezone.utc) + timedelta(days=getattr(settings, "LISTING_VALIDITY_DAYS", 30))
        machine.rejection_reason = None
        machine.is_duplicate_flag = False

        # In-app notification
        if vendor_id:
            try:
                await notify_listing_approved(db, vendor_id, machine_title, machine_slug)
            except Exception as e:
                logger.error(f"Failed to create in-app notification for approved listing {listing_id}: {e}")

        await db.commit()

        if vendor_email:
            base_origin = settings.ALLOWED_ORIGINS.split(",")[0].strip() if settings.ALLOWED_ORIGINS else "http://localhost:3000"
            listing_url = f"{base_origin}/machines/{machine_slug}"
            logger.info(f"Queuing listing approved email for {vendor_email} (Machine: '{machine_title}')")
            background_tasks.add_task(
                send_listing_approved_email,
                vendor_email,
                vendor_name,
                machine_title,
                listing_url,
            )
        else:
            logger.warning(f"Listing {listing_id} approved but no vendor email was found (vendor_id={vendor_id})")

        return {"message": f"Listing '{machine_title}' approved."}

    elif payload.action == "reject":
        if not payload.rejection_reason:
            raise HTTPException(status_code=400, detail="Rejection reason is required.")
        machine.status = MachineStatus.rejected
        machine.rejection_reason = payload.rejection_reason

        # In-app notification
        if vendor_id:
            try:
                await notify_listing_rejected(db, vendor_id, machine_title, payload.rejection_reason)
            except Exception as e:
                logger.error(f"Failed to create in-app notification for rejected listing {listing_id}: {e}")

        await db.commit()

        if vendor_email:
            logger.info(f"Queuing listing rejected email for {vendor_email} (Machine: '{machine_title}')")
            background_tasks.add_task(
                send_listing_rejected_email,
                vendor_email,
                vendor_name,
                machine_title,
                payload.rejection_reason,
            )
        else:
            logger.warning(f"Listing {listing_id} rejected but no vendor email was found (vendor_id={vendor_id})")

        return {"message": f"Listing '{machine_title}' rejected."}

    raise HTTPException(status_code=400, detail="Action must be 'approve' or 'reject'.")


# ── GET /admin/machines ─────────────────────────────────────────
@router.get("/machines")
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def get_admin_machines(
    request: Request,
    current_user: AdminUser,
    db: DBSession,
    status: Optional[str] = None,
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=100),
):
    """List all machines across the platform for admin with filtering & actions."""
    offset = (page - 1) * per_page
    stmt = (
        select(Machine)
        .options(
            selectinload(Machine.images),
            selectinload(Machine.documents),
            joinedload(Machine.vendor),
            joinedload(Machine.category),
        )
        .order_by(Machine.created_at.desc())
    )
    if status and status != "all":
        if status in ["inactive", "paused"]:
            stmt = stmt.where(
                (Machine.status == MachineStatus.paused)
                | (Machine.availability == False)
                | ((Machine.expires_at.is_not(None)) & (Machine.expires_at < func.now()))
            )
        elif status == "expired":
            stmt = stmt.where(
                (Machine.expires_at.is_not(None)) & (Machine.expires_at < func.now())
            )
        else:
            try:
                stmt = stmt.where(Machine.status == MachineStatus(status))
            except ValueError:
                pass

    total = (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar() or 0
    result = await db.execute(stmt.offset(offset).limit(per_page))
    machines = result.scalars().all()

    plate_urls = await asyncio.gather(*[_resolve_plate_url(m.serial_plate_photo_url) for m in machines])
    docs_lists = await asyncio.gather(*[_resolve_machine_docs(m.documents) for m in machines])

    items = []
    for m, plate_url, docs_out in zip(machines, plate_urls, docs_lists):
        primary_img = next((img for img in m.images if img.is_primary), None)
        if not primary_img and m.images:
            primary_img = m.images[0]
        items.append({
            "id": str(m.id),
            "slug": m.slug,
            "title": m.title,
            "make": m.make,
            "model": m.model,
            "year_of_manufacture": m.year_of_manufacture,
            "status": m.status.value if hasattr(m.status, "value") else str(m.status),
            "availability": m.availability,
            "expires_at": m.expires_at.isoformat() if m.expires_at else None,
            "is_expired": m.is_expired,
            "is_active": m.is_active,
            "rejection_reason": m.rejection_reason,
            "vendor_name": m.vendor.full_name if m.vendor else "Unknown Vendor",
            "vendor_email": m.vendor.email if m.vendor else None,
            "city": m.city,
            "state": m.state,
            "rental_price_daily": float(m.rental_price_daily) if m.rental_price_daily else None,
            "rental_price_monthly": float(m.rental_price_monthly) if m.rental_price_monthly else None,
            "rental_price_hourly": float(m.rental_price_hourly) if m.rental_price_hourly else None,
            "rental_price_weekly": float(m.rental_price_weekly) if m.rental_price_weekly else None,
            "contact_for_price": m.contact_for_price,
            "is_negotiable": getattr(m, "is_negotiable", False) or False,
            "created_at": m.created_at.isoformat() if m.created_at else None,
            "primary_image": primary_img.display_url if primary_img else None,
            "category_name": m.category.name if m.category else None,
            "is_rto_registered": m.is_rto_registered,
            "registration_number": m.registration_number,
            "chassis_number": m.chassis_number,
            "machine_serial_no": m.machine_serial_no,
            "serial_plate_photo_url": plate_url,
            "is_duplicate_flag": getattr(m, "is_duplicate_flag", False) or False,
            "duplicate_of_machine_id": str(m.duplicate_of_machine_id) if getattr(m, "duplicate_of_machine_id", None) else None,
            "ownership_docs_requested": getattr(m, "ownership_docs_requested", False) or False,
            "ownership_docs_note": getattr(m, "ownership_docs_note", None),
            "ownership_documents": docs_out,
        })

    return {
        "results": items,
        "total": total,
        "page": page,
        "per_page": per_page,
    }


# ── POST /admin/machines/{listing_id}/reactivate ───────────────
@router.post("/machines/{listing_id}/reactivate")
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def reactivate_admin_machine(
    request: Request,
    listing_id: str,
    background_tasks: BackgroundTasks,
    current_user: AdminUser,
    db: DBSession,
):
    """Admin reactivates an inactive, paused, unavailable, or expired listing."""
    result = await db.execute(
        select(Machine)
        .options(joinedload(Machine.vendor))
        .where(Machine.id == uuid.UUID(listing_id))
    )
    machine = result.scalar_one_or_none()
    if not machine:
        raise HTTPException(status_code=404, detail="Listing not found")

    from datetime import datetime, timezone, timedelta
    now = datetime.now(timezone.utc)
    validity_days = getattr(settings, "LISTING_VALIDITY_DAYS", 30)

    machine.status = MachineStatus.approved
    machine.availability = True
    machine.rejection_reason = None
    machine.approved_at = now
    machine.expires_at = now + timedelta(days=validity_days)

    # In-app notification
    if machine.vendor_id:
        try:
            await notify_listing_approved(db, machine.vendor_id, machine.title, machine.slug)
        except Exception as e:
            logger.error(f"Failed to create notification for reactivated listing {listing_id}: {e}")

    await db.commit()

    # Email vendor
    vendor = machine.vendor
    if vendor and vendor.email:
        base_origin = settings.ALLOWED_ORIGINS.split(",")[0].strip() if settings.ALLOWED_ORIGINS else "http://localhost:3000"
        listing_url = f"{base_origin}/machines/{machine.slug}"
        background_tasks.add_task(
            send_listing_approved_email,
            vendor.email,
            vendor.full_name or "Vendor",
            machine.title,
            listing_url,
        )

    return {
        "message": f"Listing '{machine.title}' has been successfully reactivated.",
        "status": "approved",
        "availability": True,
        "expires_at": machine.expires_at.isoformat() if machine.expires_at else None,
        "is_expired": False,
        "is_active": True,
    }


# ── GET /admin/stats ───────────────────────────────────────────
@router.get("/stats", response_model=AdminStatsResponse)
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def admin_stats(request: Request, current_user: AdminUser, db: DBSession):
    """Platform-wide statistics."""
    user_counts = select(
        func.count(User.id).label("total_users"),
        func.count(User.id).filter(User.role == UserRole.vendor).label("total_vendors"),
        func.count(User.id).filter(User.role == UserRole.customer).label("total_customers"),
        func.count(User.id).filter(User.role == UserRole.broker).label("total_brokers"),
    ).subquery()

    machine_counts = select(
        func.count(Machine.id).label("total_listings"),
        func.count(Machine.id).filter(Machine.status == MachineStatus.pending).label("pending_review"),
        func.count(Machine.id).filter(Machine.status == MachineStatus.approved).label("approved_listings"),
    ).subquery()

    enquiry_counts = select(
        func.count(Enquiry.id).label("total_enquiries"),
    ).subquery()

    row = (await db.execute(select(user_counts, machine_counts, enquiry_counts))).one()

    return AdminStatsResponse(
        total_users=row.total_users or 0,
        total_listings=row.total_listings or 0,
        pending_review=row.pending_review or 0,
        approved_listings=row.approved_listings or 0,
        total_vendors=row.total_vendors or 0,
        total_customers=row.total_customers or 0,
        total_brokers=row.total_brokers or 0,
        total_enquiries=row.total_enquiries or 0,
    )


# ── GET /admin/users ───────────────────────────────────────────
@router.get("/users", response_model=AdminUserListResponse)
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def list_users(
    request: Request,
    current_user: AdminUser,
    db: DBSession,
    search: Optional[str] = Query(None, max_length=100),
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=50),
):
    """List all users with optional search."""
    offset = (page - 1) * per_page
    stmt = select(User).order_by(User.created_at.desc())

    if search:
        stmt = stmt.where(
            User.email.ilike(f"%{search}%") | User.full_name.ilike(f"%{search}%")
        )

    total = (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar() or 0
    result = await db.execute(stmt.offset(offset).limit(per_page))
    users = result.scalars().all()

    from datetime import datetime, timezone
    now_utc = datetime.now(timezone.utc)
    items = [
        AdminUserResponse(
            id=str(u.id),
            email=u.email,
            full_name=u.full_name,
            role=u.role.value if hasattr(u.role, "value") else u.role,
            is_verified=u.is_verified,
            is_banned=u.is_banned,
            is_active=not u.is_banned,
            failed_login_attempts=u.failed_login_attempts or 0,
            reactivation_requested=u.reactivation_requested or False,
            reactivation_requested_at=u.reactivation_requested_at,
            reactivation_message=u.reactivation_message,
            must_change_password=bool(u.must_change_password),
            temp_password_expires_at=u.temp_password_expires_at,
            is_temp_password_expired=bool(
                u.temp_password_expires_at
                and (
                    u.temp_password_expires_at
                    if u.temp_password_expires_at.tzinfo
                    else u.temp_password_expires_at.replace(tzinfo=timezone.utc)
                )
                < now_utc
            ),
            created_at=u.created_at,
        )
        for u in users
    ]

    return AdminUserListResponse(
        results=items,
        total=total,
        page=page,
        per_page=per_page,
        total_pages=math.ceil(total / per_page) if total > 0 else 0,
    )

# ── GET /admin/vendors ─────────────────────────────────────────
@router.get("/vendors")
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def list_vendors(
    request: Request,
    current_user: AdminUser,
    db: DBSession,
    search: Optional[str] = Query(None, max_length=100),
    status: Optional[Literal["verified", "unverified", "banned"]] = Query(None),
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=50),
):
    """List all vendors with optional search and status filter."""
    offset = (page - 1) * per_page
    stmt = (
        select(User)
        .options(joinedload(User.vendor_profile))
        .where(User.role == UserRole.vendor)
        .order_by(User.created_at.desc())
    )

    if status == "verified":
        stmt = stmt.where(User.is_verified.is_(True), User.is_banned.is_(False))
    elif status == "unverified":
        stmt = stmt.where(User.is_verified.is_(False), User.is_banned.is_(False))
    elif status == "banned":
        stmt = stmt.where(User.is_banned.is_(True))

    search_clean = search.strip() if search else None
    if search_clean:
        # Escape backslashes, percent signs, and underscores for ILIKE pattern
        escaped_search = (
            search_clean.replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )
        search_pattern = f"%{escaped_search}%"
        stmt = stmt.outerjoin(User.vendor_profile).where(
            User.email.ilike(search_pattern, escape="\\")
            | User.full_name.ilike(search_pattern, escape="\\")
            | VendorProfile.company_name.ilike(search_pattern, escape="\\")
            | VendorProfile.city.ilike(search_pattern, escape="\\")
            | VendorProfile.state.ilike(search_pattern, escape="\\")
        )

    total = (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar() or 0
    result = await db.execute(stmt.offset(offset).limit(per_page))
    vendors = result.scalars().all()

    # Pre-fetch machine counts for this page of vendors
    vendor_ids = [u.id for u in vendors]
    counts_map = {}
    if vendor_ids:
        c_res = await db.execute(
            select(Machine.vendor_id, func.count(Machine.id))
            .where(Machine.vendor_id.in_(vendor_ids))
            .group_by(Machine.vendor_id)
        )
        counts_map = {row[0]: row[1] for row in c_res.all()}

    items = []
    for u in vendors:
        items.append({
            "id": str(u.id),
            "email": u.email,
            "phone": u.phone,
            "full_name": u.full_name,
            "business_name": u.vendor_profile.company_name if u.vendor_profile else None,
            "city": u.vendor_profile.city if u.vendor_profile else None,
            "state": u.vendor_profile.state if u.vendor_profile else None,
            "machines_count": counts_map.get(u.id, 0),
            "is_verified": u.is_verified,
            "is_banned": u.is_banned,
            "failed_login_attempts": u.failed_login_attempts or 0,
            "reactivation_requested": u.reactivation_requested or False,
            "reactivation_requested_at": u.reactivation_requested_at,
            "created_at": u.created_at,
        })

    return {
        "results": items,
        "total": total,
        "page": page,
        "per_page": per_page,
        "total_pages": math.ceil(total / per_page) if total > 0 else 0,
    }


# ── GET /admin/vendors/{vendor_id} ─────────────────────────────
@router.get("/vendors/{vendor_id}")
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def get_vendor_details(
    request: Request,
    vendor_id: str,
    current_user: AdminUser,
    db: DBSession,
):
    """Retrieve full vendor details including profile, fleet, metrics, and subscription."""
    try:
        vendor_uuid = uuid.UUID(vendor_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid vendor ID")

    stmt = (
        select(User)
        .options(
            joinedload(User.vendor_profile),
            selectinload(User.subscriptions).joinedload(Subscription.plan),
        )
        .where(User.id == vendor_uuid, User.role == UserRole.vendor)
    )
    result = await db.execute(stmt)
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="Vendor not found")

    # Fetch all machines for this vendor
    m_stmt = (
        select(Machine)
        .options(
            selectinload(Machine.images),
            joinedload(Machine.category),
        )
        .where(Machine.vendor_id == vendor_uuid)
        .order_by(Machine.created_at.desc())
    )
    m_res = await db.execute(m_stmt)
    machines = m_res.scalars().all()

    # Enquiries count & recent enquiries
    enq_count_res = await db.execute(
        select(func.count(Enquiry.id)).where(Enquiry.vendor_id == vendor_uuid)
    )
    total_enquiries = enq_count_res.scalar() or 0

    recent_enq_res = await db.execute(
        select(Enquiry)
        .options(joinedload(Enquiry.machine))
        .where(Enquiry.vendor_id == vendor_uuid)
        .order_by(Enquiry.created_at.desc())
        .limit(10)
    )
    recent_enquiries = recent_enq_res.scalars().all()

    # Active subscription
    active_sub = next((s for s in user.subscriptions if s.status == SubscriptionStatus.active), None)
    if not active_sub and user.subscriptions:
        active_sub = sorted(user.subscriptions, key=lambda s: s.created_at, reverse=True)[0]

    # Stats breakdown
    total_machines = len(machines)
    active_machines = sum(1 for m in machines if m.status == MachineStatus.approved and (m.availability is not False))
    pending_machines = sum(1 for m in machines if m.status == MachineStatus.pending)
    paused_machines = sum(1 for m in machines if m.status == MachineStatus.paused or m.availability is False)
    rejected_machines = sum(1 for m in machines if m.status == MachineStatus.rejected)

    vp = user.vendor_profile

    machine_items = []
    for m in machines:
        primary_img = next((img.display_url for img in m.images if img.is_primary), None)
        if not primary_img and m.images:
            primary_img = m.images[0].display_url

        machine_items.append({
            "id": str(m.id),
            "slug": m.slug,
            "title": m.title,
            "make": m.make,
            "model": m.model,
            "year_of_manufacture": m.year_of_manufacture,
            "status": m.status.value if hasattr(m.status, "value") else str(m.status),
            "availability": m.availability,
            "city": m.city,
            "state": m.state,
            "category_name": m.category.name if m.category else None,
            "rental_price_daily": float(m.rental_price_daily) if m.rental_price_daily else None,
            "rental_price_monthly": float(m.rental_price_monthly) if m.rental_price_monthly else None,
            "purchase_price": float(m.purchase_price) if m.purchase_price else None,
            "contact_for_price": m.contact_for_price,
            "views_count": m.views_count,
            "enquiries_count": m.enquiries_count,
            "primary_image": primary_img,
            "created_at": m.created_at,
        })

    enquiry_items = [
        {
            "id": str(e.id),
            "requirement_type": e.requirement_type.value if hasattr(e.requirement_type, "value") else str(e.requirement_type),
            "customer_company": e.customer_company,
            "location_of_use": e.location_of_use,
            "status": e.status.value if hasattr(e.status, "value") else str(e.status),
            "machine_title": e.machine.title if e.machine else None,
            "created_at": e.created_at,
        }
        for e in recent_enquiries
    ]

    return {
        "id": str(user.id),
        "email": user.email,
        "phone": user.phone,
        "full_name": user.full_name,
        "avatar_url": user.avatar_url,
        "role": user.role.value if hasattr(user.role, "value") else str(user.role),
        "is_verified": user.is_verified,
        "is_banned": user.is_banned,
        "failed_login_attempts": user.failed_login_attempts or 0,
        "reactivation_requested": user.reactivation_requested or False,
        "reactivation_requested_at": user.reactivation_requested_at,
        "created_at": user.created_at,
        "vendor_profile": {
            "id": str(vp.id) if vp else None,
            "company_name": vp.company_name if vp else user.full_name,
            "gstin": vp.gstin if vp else None,
            "pan": vp.pan if vp else None,
            "business_type": vp.business_type if vp else None,
            "description": vp.description if vp else None,
            "city": vp.city if vp else None,
            "state": vp.state if vp else None,
            "profile_photo_url": vp.profile_photo_url if vp else None,
            "is_verified": vp.is_verified if vp else user.is_verified,
            "response_rate": vp.response_rate if vp else None,
            "member_since": vp.member_since if vp else user.created_at,
            "total_views": vp.total_views if vp else 0,
        } if vp else None,
        "stats": {
            "total_machines": total_machines,
            "active_machines": active_machines,
            "pending_machines": pending_machines,
            "paused_machines": paused_machines,
            "rejected_machines": rejected_machines,
            "total_enquiries": total_enquiries,
        },
        "subscription": {
            "id": str(active_sub.id) if active_sub else None,
            "status": active_sub.status.value if (active_sub and hasattr(active_sub.status, "value")) else (str(active_sub.status) if active_sub else None),
            "plan_code": active_sub.plan.plan_code if (active_sub and active_sub.plan) else "free",
            "plan_name": active_sub.plan.name if (active_sub and active_sub.plan) else "Free Vendor",
            "price_monthly": float(active_sub.plan.price_monthly) if (active_sub and active_sub.plan) else 0.0,
            "active_listing_limit": active_sub.plan.active_listing_limit if (active_sub and active_sub.plan) else None,
            "current_period_end": active_sub.current_period_end if active_sub else None,
            "created_at": active_sub.created_at if active_sub else None,
        } if active_sub else None,
        "machines": machine_items,
        "recent_enquiries": enquiry_items,
    }


class VendorVerificationRequest(BaseModel):
    is_verified: bool


async def _apply_user_verification(
    user: User,
    is_verified: bool,
    current_user: User,
    db: DBSession,
) -> dict:
    """Update verification status on a user (and vendor_profile if present)."""
    if user.id == current_user.id and not is_verified:
        raise HTTPException(
            status_code=400,
            detail="Cannot revoke verification on your own admin account.",
        )

    user.is_verified = is_verified
    if user.vendor_profile:
        user.vendor_profile.is_verified = is_verified
    await db.commit()

    role_val = user.role.value if hasattr(user.role, "value") else str(user.role)
    role_label = role_val.capitalize()
    return {
        "message": f"{role_label} {'verified' if is_verified else 'verification revoked'} successfully.",
        "is_verified": is_verified,
    }


# ── PATCH /admin/vendors/{vendor_id}/verify ────────────────────
@router.patch("/vendors/{vendor_id}/verify")
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def update_vendor_verification(
    request: Request,
    vendor_id: str,
    payload: VendorVerificationRequest,
    current_user: AdminUser,
    db: DBSession,
):
    """Update vendor verification status."""
    try:
        vendor_uuid = uuid.UUID(vendor_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid vendor ID")

    stmt = select(User).options(joinedload(User.vendor_profile)).where(User.id == vendor_uuid, User.role == UserRole.vendor)
    result = await db.execute(stmt)
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="Vendor not found")

    return await _apply_user_verification(user, payload.is_verified, current_user, db)


# ── PATCH /admin/users/{user_id}/verify ────────────────────────
@router.patch("/users/{user_id}/verify")
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def update_user_verification(
    request: Request,
    user_id: str,
    payload: VendorVerificationRequest,
    current_user: AdminUser,
    db: DBSession,
):
    """Verify or revoke verification for any user (customer, vendor, or broker)."""
    try:
        user_uuid = uuid.UUID(user_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid user ID")

    stmt = select(User).options(joinedload(User.vendor_profile)).where(User.id == user_uuid)
    result = await db.execute(stmt)
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    return await _apply_user_verification(user, payload.is_verified, current_user, db)


# ── PATCH /admin/users/{user_id}/ban ──────────────────────────
@router.patch("/users/{user_id}/ban")
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def ban_user(request: Request, user_id: str, current_user: AdminUser, db: DBSession):
    try:
        user_uuid = uuid.UUID(user_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid user ID")

    result = await db.execute(select(User).where(User.id == user_uuid))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if user.id == current_user.id:
        raise HTTPException(status_code=400, detail="Cannot ban your own admin account.")
    user.is_banned = not user.is_banned
    if not user.is_banned:
        user.failed_login_attempts = 0
        user.reactivation_requested = False
    await db.commit()
    return {
        "message": f"User {'banned' if user.is_banned else 'unbanned'}.",
        "is_banned": user.is_banned,
    }


# ── POST /admin/users/{user_id}/reactivate ────────────────────
@router.post("/users/{user_id}/reactivate")
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def reactivate_user(
    request: Request,
    user_id: str,
    background_tasks: BackgroundTasks,
    current_user: AdminUser,
    db: DBSession,
    payload: Optional[AdminTempPasswordPayload] = None,
):
    """Admin approves account reactivation: resets failed attempts, generates new 24h temp password, and emails user."""
    from datetime import datetime, timezone, timedelta
    from supabase import create_client

    result = await db.execute(select(User).where(User.id == uuid.UUID(user_id)))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    # Set or generate fresh compliant temporary password
    if payload and payload.temp_password and payload.temp_password.strip():
        temp_password = validate_temporary_password(payload.temp_password)
    else:
        temp_password = _gen_temp_password()

    # Update or reconcile in Supabase Auth
    from app.services.auth_sync import sync_supabase_user_password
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
        logger.error("Failed to update auth credentials for reactivation: %s", e)
        raise HTTPException(status_code=502, detail="Authentication service temporarily unavailable. Please try again.")

    user.auth_uid = auth_uid
    user.is_banned = False
    user.failed_login_attempts = 0
    user.reactivation_requested = False
    user.reactivation_requested_at = None
    user.reactivation_message = None
    user.must_change_password = True
    user.temp_password_expires_at = datetime.now(timezone.utc) + timedelta(hours=24)
    user.is_verified = False

    try:
        await db.commit()
    except Exception as commit_err:
        await db.rollback()
        if was_created:
            try:
                supabase.auth.admin.delete_user(str(auth_uid))
            except Exception as cleanup_err:
                logger.warning("Failed to clean up orphan Supabase user %s: %s", auth_uid, cleanup_err)
        logger.error("Commit failed during reactivation for %s: %s", user.email, commit_err)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to commit account reactivation. Please try again.",
        )

    # Email new credentials to user
    background_tasks.add_task(
        send_account_reactivated_email,
        user.email,
        user.full_name,
        temp_password,
    )

    return {
        "success": True,
        "message": f"Account for {user.email} has been reactivated. A new temporary password (valid for 24 hours) has been sent to their email.",
    }


# ── POST /admin/users/{user_id}/reissue-temp-password ─────────
@router.post("/users/{user_id}/reissue-temp-password")
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def reissue_user_temporary_password(
    user_id: str,
    request: Request,
    admin: AdminUser,
    background_tasks: BackgroundTasks,
    db: DBSession,
    payload: Optional[AdminTempPasswordPayload] = None,
):
    """Admin reissues a fresh 24-hour temporary password for a user and emails it."""
    from datetime import datetime, timezone, timedelta
    from supabase import create_client
    from app.services.email_service import send_temporary_password_reissued_email

    try:
        user_uuid = uuid.UUID(user_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid user ID format.")

    result = await db.execute(select(User).where(User.id == user_uuid))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")

    if payload and payload.temp_password and payload.temp_password.strip():
        temp_password = validate_temporary_password(payload.temp_password)
    else:
        temp_password = _gen_temp_password()
    from app.services.auth_sync import sync_supabase_user_password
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
        logger.error("Failed to sync Supabase user for %s: %s", user.email, e)
        raise HTTPException(status_code=502, detail="Authentication service temporarily unavailable.")

    user.auth_uid = auth_uid
    user.failed_login_attempts = 0
    user.must_change_password = True
    user.temp_password_expires_at = datetime.now(timezone.utc) + timedelta(hours=24)
    if user.is_banned:
        user.is_banned = False
        user.reactivation_requested = False

    try:
        await db.commit()
    except Exception as commit_err:
        await db.rollback()
        if was_created:
            try:
                supabase.auth.admin.delete_user(str(auth_uid))
            except Exception as cleanup_err:
                logger.warning("Failed to clean up orphan Supabase user %s: %s", auth_uid, cleanup_err)
        logger.error("Commit failed during temporary password reissue for %s: %s", user.email, commit_err)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to commit user credentials update. Please try again.",
        )

    background_tasks.add_task(
        send_temporary_password_reissued_email,
        user.email,
        user.full_name or "User",
        temp_password,
    )

    return {
        "success": True,
        "message": f"New temporary password generated and emailed to {user.email} (valid for 24 hours).",
    }


# ── GET /admin/analytics/timeseries ────────────────────────────
@router.get("/analytics/timeseries")
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def analytics_timeseries(
    request: Request,
    current_user: AdminUser,
    db: DBSession,
    days: int = Query(30, ge=1, le=365),
):
    """Return daily platform analytics for charting."""
    from datetime import datetime, timedelta

    start_date = datetime.utcnow().date() - timedelta(days=days - 1)

    # Platform analytics (daily rollup)
    pa_result = await db.execute(
        select(PlatformAnalytics)
        .where(PlatformAnalytics.date >= start_date)
        .order_by(PlatformAnalytics.date)
    )
    pa_rows = pa_result.scalars().all()
    pa_map = {str(row.date): row for row in pa_rows}

    # Machine creation counts per day
    from sqlalchemy import cast, Date
    machine_counts = await db.execute(
        select(
            cast(Machine.created_at, Date).label("date"),
            func.count(Machine.id).label("count"),
        )
        .where(Machine.created_at >= start_date)
        .group_by(cast(Machine.created_at, Date))
        .order_by(cast(Machine.created_at, Date))
    )
    machine_daily = {str(row.date): row.count for row in machine_counts.all()}

    # User registration counts per day
    user_counts = await db.execute(
        select(
            cast(User.created_at, Date).label("date"),
            func.count(User.id).label("count"),
        )
        .where(User.created_at >= start_date)
        .group_by(cast(User.created_at, Date))
        .order_by(cast(User.created_at, Date))
    )
    user_daily = {str(row.date): row.count for row in user_counts.all()}

    # Enquiry counts per day
    enquiry_counts = await db.execute(
        select(
            cast(Enquiry.created_at, Date).label("date"),
            func.count(Enquiry.id).label("count"),
        )
        .where(Enquiry.created_at >= start_date)
        .group_by(cast(Enquiry.created_at, Date))
        .order_by(cast(Enquiry.created_at, Date))
    )
    enquiry_daily = {str(row.date): row.count for row in enquiry_counts.all()}

    # Build time series
    timeseries = []
    for i in range(days):
        d = (start_date + timedelta(days=i)).isoformat()
        pa = pa_map.get(d)
        timeseries.append({
            "date": d,
            "dau": pa.dau if pa else 0,
            "new_users": pa.new_users if pa else user_daily.get(d, 0),
            "new_listings": pa.new_listings if pa else machine_daily.get(d, 0),
            "total_enquiries": pa.total_enquiries if pa else enquiry_daily.get(d, 0),
            "total_revenue": float(pa.total_revenue) if pa and pa.total_revenue else 0,
        })

    user_sub = select(
        func.count(User.id).label("total_users"),
        func.count(User.id).filter(User.role == UserRole.vendor).label("total_vendors"),
    ).subquery()

    machine_sub = select(
        func.count(Machine.id).label("total_listings"),
        func.count(Machine.id).filter(Machine.status == MachineStatus.approved).label("approved_listings"),
    ).subquery()

    enquiry_sub = select(
        func.count(Enquiry.id).label("total_enquiries"),
    ).subquery()

    sub_counts = select(
        func.count(Subscription.id).filter(Subscription.status == "active").label("active_subscriptions"),
        func.coalesce(func.sum(Subscription.amount_paid).filter(Subscription.status == "active"), 0).label("total_revenue"),
    ).subquery()

    row = (await db.execute(select(user_sub, machine_sub, enquiry_sub, sub_counts))).one()

    return {
        "timeseries": timeseries,
        "totals": {
            "total_users": row.total_users or 0,
            "total_vendors": row.total_vendors or 0,
            "total_listings": row.total_listings or 0,
            "approved_listings": row.approved_listings or 0,
            "total_enquiries": row.total_enquiries or 0,
            "active_subscriptions": row.active_subscriptions or 0,
            "total_revenue": float(row.total_revenue or 0),
        },
    }


# ── Equipment Master Catalog Admin APIs ──────────────────────────

from pydantic import BaseModel, Field

class MasterCatalogItemCreate(BaseModel):
    category_name: str = Field(..., min_length=2, max_length=100)
    make: str = Field(..., min_length=1, max_length=100)
    model: str = Field(..., min_length=1, max_length=200)
    capacity_specs: Optional[str] = Field(None, max_length=300)

class BulkMasterCatalogItemCreate(BaseModel):
    items: List[MasterCatalogItemCreate]

class BulkMasterCatalogAnalyzeRequest(BaseModel):
    items: List[MasterCatalogItemCreate]

class MasterCatalogItemUpdate(BaseModel):
    category_name: Optional[str] = Field(None, min_length=2, max_length=100)
    make: Optional[str] = Field(None, min_length=1, max_length=100)
    model: Optional[str] = Field(None, min_length=1, max_length=200)
    capacity_specs: Optional[str] = Field(None, max_length=300)

class AddListingToMasterRequest(BaseModel):
    category_name: Optional[str] = None
    make: Optional[str] = None
    model: Optional[str] = None
    capacity_specs: Optional[str] = None
    add_type: str = "both"  # "make_only", "model_only", "both"

class AdminCategoryCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=100)
    slug: Optional[str] = Field(None, max_length=120)
    icon_url: Optional[str] = None
    description: Optional[str] = None
    sort_order: int = 0
    is_active: bool = True

class AdminCategoryUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=2, max_length=100)
    slug: Optional[str] = Field(None, max_length=120)
    icon_url: Optional[str] = None
    description: Optional[str] = None
    sort_order: Optional[int] = None
    is_active: Optional[bool] = None


@router.get("/master-catalog")
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def get_admin_master_catalog(
    request: Request,
    current_user: AdminUser,
    db: DBSession,
    search: Optional[str] = Query(None, max_length=100),
    category: Optional[str] = Query(None, max_length=100),
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=200),
):
    """Admin endpoint to list, search, and filter all equipment master data."""
    from app.models.machine import EquipmentMasterCatalog

    offset = (page - 1) * per_page
    stmt = select(EquipmentMasterCatalog).order_by(
        case((func.lower(EquipmentMasterCatalog.category_name).like("other%"), 1), else_=0),
        func.lower(EquipmentMasterCatalog.category_name).asc(),
        case((func.lower(EquipmentMasterCatalog.make).like("other%"), 1), else_=0),
        func.lower(EquipmentMasterCatalog.make).asc(),
        case((func.lower(EquipmentMasterCatalog.model).like("other%"), 1), else_=0),
        func.lower(EquipmentMasterCatalog.model).asc(),
    )

    if search:
        s = f"%{search}%"
        stmt = stmt.where(
            EquipmentMasterCatalog.category_name.ilike(s) |
            EquipmentMasterCatalog.make.ilike(s) |
            EquipmentMasterCatalog.model.ilike(s) |
            EquipmentMasterCatalog.capacity_specs.ilike(s)
        )
    if category and category != "all":
        stmt = stmt.where(EquipmentMasterCatalog.category_name.ilike(category))

    total = (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar() or 0
    result = await db.execute(stmt.offset(offset).limit(per_page))
    items = result.scalars().all()

    return {
        "results": [
            {
                "id": str(i.id),
                "category_name": i.category_name,
                "make": i.make,
                "model": i.model,
                "capacity_specs": i.capacity_specs,
                "created_at": i.created_at.isoformat() if i.created_at else None,
            }
            for i in items
        ],
        "total": total,
        "page": page,
        "per_page": per_page,
        "total_pages": math.ceil(total / per_page) if total > 0 else 0,
    }


@router.post("/master-catalog")
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def create_master_catalog_item(
    request: Request,
    payload: MasterCatalogItemCreate,
    current_user: AdminUser,
    db: DBSession,
):
    """Add a new equipment make/model/capacity to the master catalog."""
    from app.models.machine import EquipmentMasterCatalog

    category_name = payload.category_name.strip().upper()
    make = payload.make.strip()
    model = payload.model.strip()
    capacity_specs = payload.capacity_specs.strip() if payload.capacity_specs else None

    if not category_name or not make or not model:
        raise HTTPException(status_code=400, detail="Category, Make, and Model are required.")

    # Check for duplicate
    existing = await db.execute(
        select(EquipmentMasterCatalog).where(
            EquipmentMasterCatalog.category_name.ilike(category_name),
            EquipmentMasterCatalog.make.ilike(make),
            EquipmentMasterCatalog.model.ilike(model),
        )
    )
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=409, detail=f"Model '{model}' for make '{make}' already exists under '{category_name}'.")

    new_item = EquipmentMasterCatalog(
        category_name=category_name,
        make=make,
        model=model,
        capacity_specs=capacity_specs,
    )
    db.add(new_item)
    # Ensure category is synchronized into Category table
    await ensure_categories_synced_for_names(db, [category_name])
    await db.commit()
    await db.refresh(new_item)

    return {
        "id": str(new_item.id),
        "category_name": new_item.category_name,
        "make": new_item.make,
        "model": new_item.model,
        "capacity_specs": new_item.capacity_specs,
        "message": f"Successfully added {make} {model} to master catalog.",
    }


@router.put("/master-catalog/{item_id}")
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def update_master_catalog_item(
    request: Request,
    item_id: str,
    payload: MasterCatalogItemUpdate,
    current_user: AdminUser,
    db: DBSession,
):
    """Edit an existing master catalog entry."""
    from app.models.machine import EquipmentMasterCatalog

    result = await db.execute(
        select(EquipmentMasterCatalog).where(EquipmentMasterCatalog.id == uuid.UUID(item_id))
    )
    item = result.scalar_one_or_none()
    if not item:
        raise HTTPException(status_code=404, detail="Master catalog item not found.")

    if payload.category_name is not None:
        item.category_name = payload.category_name.strip().upper()
        await ensure_categories_synced_for_names(db, [item.category_name])
    if payload.make is not None:
        item.make = payload.make.strip()
    if payload.model is not None:
        item.model = payload.model.strip()
    if payload.capacity_specs is not None:
        item.capacity_specs = payload.capacity_specs.strip() if payload.capacity_specs else None

    await db.commit()
    await db.refresh(item)

    return {
        "id": str(item.id),
        "category_name": item.category_name,
        "make": item.make,
        "model": item.model,
        "capacity_specs": item.capacity_specs,
        "message": "Master catalog item updated successfully.",
    }


@router.delete("/master-catalog/{item_id}")
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def delete_master_catalog_item(
    request: Request,
    item_id: str,
    current_user: AdminUser,
    db: DBSession,
):
    """Delete an entry from the equipment master catalog."""
    from app.models.machine import EquipmentMasterCatalog

    result = await db.execute(
        select(EquipmentMasterCatalog).where(EquipmentMasterCatalog.id == uuid.UUID(item_id))
    )
    item = result.scalar_one_or_none()
    if not item:
        raise HTTPException(status_code=404, detail="Master catalog item not found.")

    await db.delete(item)
    await db.commit()
    return {"message": f"Deleted {item.make} {item.model} from master catalog."}


@router.post("/review-queue/{listing_id}/add-to-master")
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def add_listing_to_master(
    request: Request,
    listing_id: str,
    payload: AddListingToMasterRequest,
    current_user: AdminUser,
    db: DBSession,
):
    """
    Admin action to add make/model from a reviewed listing directly into the master catalog.
    Supports adding Make only (with placeholder or base model), Model only, or Both.
    """
    from app.models.machine import EquipmentMasterCatalog

    # Fetch listing
    result = await db.execute(
        select(Machine)
        .options(joinedload(Machine.category))
        .where(Machine.id == uuid.UUID(listing_id))
    )
    machine = result.scalar_one_or_none()
    if not machine:
        raise HTTPException(status_code=404, detail="Listing not found.")

    category_name = (payload.category_name or (machine.category.name if machine.category else "GENERAL")).strip().upper()
    make = (payload.make or machine.make).strip()
    model = (payload.model or machine.model).strip()
    capacity_specs = (payload.capacity_specs or machine.capacity_specs or "").strip() or None

    # Check if already in master catalog
    existing = await db.execute(
        select(EquipmentMasterCatalog).where(
            EquipmentMasterCatalog.category_name.ilike(category_name),
            EquipmentMasterCatalog.make.ilike(make),
            EquipmentMasterCatalog.model.ilike(model),
        )
    )
    if existing.scalar_one_or_none():
        return {
            "already_exists": True,
            "message": f"'{make} - {model}' is already present in the master catalog.",
        }

    new_item = EquipmentMasterCatalog(
        category_name=category_name,
        make=make,
        model=model,
        capacity_specs=capacity_specs,
    )
    db.add(new_item)
    # Ensure category is synchronized into Category table
    await ensure_categories_synced_for_names(db, [category_name])
    await db.commit()
    await db.refresh(new_item)

    return {
        "success": True,
        "id": str(new_item.id),
        "category_name": new_item.category_name,
        "make": new_item.make,
        "model": new_item.model,
        "capacity_specs": new_item.capacity_specs,
        "message": f"Added '{make} - {model}' under '{category_name}' to the master catalog.",
    }


def parse_tabular_or_csv_rows(content: bytes, filename: str) -> List[Dict[str, Optional[str]]]:
    raw_rows = []
    lower_fn = filename.lower() if filename else ""
    if lower_fn.endswith(".xlsx") or lower_fn.endswith(".xls"):
        import openpyxl
        wb = openpyxl.load_workbook(filename=io.BytesIO(content), data_only=True)
        sheet = wb.active
        for row in sheet.iter_rows(values_only=True):
            if any(cell is not None and str(cell).strip() != "" for cell in row):
                raw_rows.append([str(cell).strip() if cell is not None else "" for cell in row])
    else:
        # CSV or text
        try:
            text_data = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            text_data = content.decode("latin-1")
        
        sample = text_data[:2048]
        delimiter = "\t" if "\t" in sample and sample.count("\t") > sample.count(",") else ","
        reader = csv.reader(io.StringIO(text_data), delimiter=delimiter)
        for row in reader:
            if any(cell.strip() for cell in row):
                raw_rows.append([cell.strip() for cell in row])

    if not raw_rows:
        return []

    # Detect header row
    header_indices = {"category": -1, "make": -1, "model": -1, "capacity": -1}
    first_row = [str(c).lower().strip() for c in raw_rows[0]]
    for idx, col in enumerate(first_row):
        if any(k in col for k in ["category", "cat"]):
            header_indices["category"] = idx
        elif any(k in col for k in ["make", "brand", "manufacturer"]):
            header_indices["make"] = idx
        elif any(k in col for k in ["model", "model no", "model number"]):
            header_indices["model"] = idx
        elif any(k in col for k in ["spec", "capacity", "detail", "description"]):
            header_indices["capacity"] = idx

    has_header = (header_indices["category"] >= 0 or header_indices["make"] >= 0 or header_indices["model"] >= 0)
    data_rows = raw_rows[1:] if has_header else raw_rows

    cat_idx = header_indices["category"] if header_indices["category"] >= 0 else 0
    mk_idx = header_indices["make"] if header_indices["make"] >= 0 else 1
    md_idx = header_indices["model"] if header_indices["model"] >= 0 else 2
    cap_idx = header_indices["capacity"] if header_indices["capacity"] >= 0 else (3 if len(raw_rows[0]) > 3 else -1)

    parsed_items = []
    for r in data_rows:
        cat = r[cat_idx].strip() if len(r) > cat_idx else ""
        mk = r[mk_idx].strip() if len(r) > mk_idx else ""
        md = r[md_idx].strip() if len(r) > md_idx else ""
        cap = r[cap_idx].strip() if cap_idx >= 0 and len(r) > cap_idx else None
        
        # Skip repeated header if present
        if cat.lower() in ["category", "cat"] and mk.lower() in ["make", "brand"]:
            continue
            
        parsed_items.append({
            "category_name": cat,
            "make": mk,
            "model": md,
            "capacity_specs": cap or None,
        })
        
    return parsed_items


def analyze_master_catalog_items(raw_items: List[Dict[str, Any]], existing_db_set: set) -> Dict[str, Any]:
    new_items = []
    existing_items = []
    duplicate_in_file_items = []
    invalid_items = []
    seen_in_file = set()

    for item in raw_items:
        cat = (item.get("category_name") or "").strip().upper()
        mk = (item.get("make") or "").strip()
        md = (item.get("model") or "").strip()
        cap = (item.get("capacity_specs") or "").strip() or None

        if not cat or not mk or not md:
            invalid_items.append({
                "item": item,
                "reason": "Missing required Category, Make, or Model",
            })
            continue

        key = (cat.lower(), mk.lower(), md.lower())
        item_obj = {
            "category_name": cat,
            "make": mk,
            "model": md,
            "capacity_specs": cap,
        }

        if key in seen_in_file:
            duplicate_in_file_items.append(item_obj)
            continue
        seen_in_file.add(key)

        if key in existing_db_set:
            existing_items.append(item_obj)
        else:
            new_items.append(item_obj)

    return {
        "total_rows": len(raw_items),
        "new_count": len(new_items),
        "existing_count": len(existing_items),
        "duplicate_in_file_count": len(duplicate_in_file_items),
        "invalid_count": len(invalid_items),
        "new_items": new_items,
        "existing_items": existing_items,
        "duplicate_in_file_items": duplicate_in_file_items,
        "invalid_items": invalid_items,
    }


@router.post("/master-catalog/analyze")
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def analyze_master_catalog_payload(
    request: Request,
    payload: BulkMasterCatalogAnalyzeRequest,
    current_user: AdminUser,
    db: DBSession,
):
    """Pre-upload analysis of master catalog items to detect new vs existing/duplicate machines."""
    if not payload.items:
        raise HTTPException(status_code=400, detail="No items provided for analysis.")

    existing_rows = await db.execute(
        select(
            func.lower(EquipmentMasterCatalog.category_name),
            func.lower(EquipmentMasterCatalog.make),
            func.lower(EquipmentMasterCatalog.model),
        )
    )
    existing_db_set = set(existing_rows.all())

    items_dicts = [item.model_dump() for item in payload.items]
    return analyze_master_catalog_items(items_dicts, existing_db_set)


@router.post("/master-catalog/upload-file")
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def analyze_master_catalog_file(
    request: Request,
    file: UploadFile = File(...),
    current_user: AdminUser = None,
    db: DBSession = None,
):
    """Parse and analyze uploaded Excel/CSV file to preview new vs existing machines before confirmation."""
    if not file.filename:
        raise HTTPException(status_code=400, detail="No file selected.")

    allowed_exts = (".xlsx", ".xls", ".csv", ".tsv", ".txt")
    if not any(file.filename.lower().endswith(ext) for ext in allowed_exts):
        raise HTTPException(
            status_code=400,
            detail="Invalid file format. Please upload an Excel (.xlsx, .xls) or CSV (.csv, .txt) file.",
        )

    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="File size exceeds 10MB limit.")

    try:
        parsed_items = parse_tabular_or_csv_rows(content, file.filename)
    except Exception as e:
        logger.error(f"Error parsing master catalog file: {e}")
        raise HTTPException(
            status_code=400,
            detail=f"Failed to parse file: {str(e)}. Please check format.",
        )

    if not parsed_items:
        raise HTTPException(
            status_code=400,
            detail="No valid machine rows could be extracted. Required columns: Category, Make, Model.",
        )

    existing_rows = await db.execute(
        select(
            func.lower(EquipmentMasterCatalog.category_name),
            func.lower(EquipmentMasterCatalog.make),
            func.lower(EquipmentMasterCatalog.model),
        )
    )
    existing_db_set = set(existing_rows.all())

    analysis = analyze_master_catalog_items(parsed_items, existing_db_set)
    analysis["filename"] = file.filename
    return analysis


@router.post("/master-catalog/bulk")
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def bulk_create_master_catalog_items(
    request: Request,
    payload: BulkMasterCatalogItemCreate,
    current_user: AdminUser,
    db: DBSession,
):
    """Bulk import equipment makes and models into the master catalog, ignoring existing machines."""
    if not payload.items:
        raise HTTPException(status_code=400, detail="No items provided in bulk payload.")

    if len(payload.items) > 5000:
        raise HTTPException(status_code=400, detail="Maximum 5,000 items per bulk upload.")

    # Fetch existing items from DB in one fast set query
    existing_rows = await db.execute(
        select(
            func.lower(EquipmentMasterCatalog.category_name),
            func.lower(EquipmentMasterCatalog.make),
            func.lower(EquipmentMasterCatalog.model),
        )
    )
    existing_db_set = set(existing_rows.all())

    added_count = 0
    skipped_count = 0
    added_items = []
    skipped_items = []
    seen_keys = set()

    for item_data in payload.items:
        cat = item_data.category_name.strip().upper()
        mk = item_data.make.strip()
        md = item_data.model.strip()
        cap = item_data.capacity_specs.strip() if item_data.capacity_specs else None

        if not cat or not mk or not md:
            skipped_count += 1
            skipped_items.append({
                "category_name": cat,
                "make": mk,
                "model": md,
                "reason": "Missing Category, Make, or Model",
            })
            continue

        unique_key = (cat.lower(), mk.lower(), md.lower())
        if unique_key in seen_keys:
            skipped_count += 1
            skipped_items.append({
                "category_name": cat,
                "make": mk,
                "model": md,
                "reason": "Duplicate within uploaded list",
            })
            continue
        seen_keys.add(unique_key)

        if unique_key in existing_db_set:
            skipped_count += 1
            skipped_items.append({
                "category_name": cat,
                "make": mk,
                "model": md,
                "reason": "Already exists in master catalog",
            })
            continue

        new_entry = EquipmentMasterCatalog(
            category_name=cat,
            make=mk,
            model=md,
            capacity_specs=cap,
        )
        db.add(new_entry)
        added_count += 1
        added_items.append({
            "category_name": cat,
            "make": mk,
            "model": md,
            "capacity_specs": cap,
        })
        existing_db_set.add(unique_key)

    if added_count > 0:
        # Sync all unique categories in the bulk payload with the categories table
        bulk_cat_names = [item_data.category_name for item_data in payload.items]
        await ensure_categories_synced_for_names(db, bulk_cat_names)
        await db.commit()

    return {
        "added": added_count,
        "skipped": skipped_count,
        "total_processed": len(payload.items),
        "added_items": added_items,
        "skipped_items": skipped_items,
        "message": f"Successfully added {added_count} new machines. {skipped_count} existing/duplicate machines were ignored.",
    }


# ── Category Master Data Admin APIs ──────────────────────────────

@router.post("/categories/sync-master")
@router.post("/categories/sync")
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def sync_categories_with_master(
    request: Request,
    current_user: AdminUser,
    db: DBSession,
):
    """Explicitly trigger synchronization between equipment master catalog and category registry."""
    result = await sync_all_categories_from_master(db)
    return result


@router.get("/categories")
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def get_admin_categories(
    request: Request,
    current_user: AdminUser,
    db: DBSession,
):
    """List all categories with live listing counts for admin management, auto-synced with master data."""
    # Ensure categories are synced from master data
    await sync_all_categories_from_master(db)

    result = await db.execute(
        select(
            Category,
            func.count(Machine.id).label("total_listings"),
            func.count(func.nullif(Machine.status != MachineStatus.approved, True)).label("approved_listings"),
        )
        .outerjoin(Machine, Machine.category_id == Category.id)
        .options(selectinload(Category.sub_categories))
        .group_by(Category.id)
        .order_by(
            case((func.lower(Category.name).like("other%"), 1), else_=0),
            func.lower(Category.name).asc(),
        )
    )
    rows = result.all()

    return [
        {
            "id": str(row.Category.id),
            "name": row.Category.name,
            "slug": row.Category.slug,
            "icon_url": row.Category.icon_url,
            "description": row.Category.description,
            "sort_order": row.Category.sort_order,
            "is_active": row.Category.is_active,
            "total_listings": row.total_listings,
            "approved_listings": row.approved_listings,
            "sub_categories": [
                {
                    "id": str(sc.id),
                    "name": sc.name,
                    "slug": sc.slug,
                }
                for sc in (row.Category.sub_categories or [])
            ],
        }
        for row in rows
    ]


@router.post("/categories")
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def create_admin_category(
    request: Request,
    payload: AdminCategoryCreate,
    current_user: AdminUser,
    db: DBSession,
):
    """Create a new platform category."""
    name = payload.name.strip()
    slug = payload.slug.strip().lower() if payload.slug else re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')

    # Check for name/slug collisions
    existing = await db.execute(
        select(Category).where(
            (Category.name.ilike(name)) | (Category.slug == slug)
        )
    )
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=409, detail=f"A category with name '{name}' or slug '{slug}' already exists.")

    new_cat = Category(
        name=name,
        slug=slug,
        icon_url=payload.icon_url.strip() if payload.icon_url else None,
        description=payload.description.strip() if payload.description else None,
        sort_order=payload.sort_order,
        is_active=payload.is_active,
    )
    db.add(new_cat)
    await db.commit()
    await db.refresh(new_cat)

    return {
        "id": str(new_cat.id),
        "name": new_cat.name,
        "slug": new_cat.slug,
        "icon_url": new_cat.icon_url,
        "description": new_cat.description,
        "sort_order": new_cat.sort_order,
        "is_active": new_cat.is_active,
        "message": f"Category '{new_cat.name}' created successfully.",
    }


@router.put("/categories/{category_id}")
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def update_admin_category(
    request: Request,
    category_id: str,
    payload: AdminCategoryUpdate,
    current_user: AdminUser,
    db: DBSession,
):
    """Update details of an existing category."""
    result = await db.execute(select(Category).where(Category.id == uuid.UUID(category_id)))
    cat = result.scalar_one_or_none()
    if not cat:
        raise HTTPException(status_code=404, detail="Category not found.")

    if payload.name is not None:
        new_name = payload.name.strip()
        # Check duplicate name if changed
        if new_name.lower() != cat.name.lower():
            dup = await db.execute(select(Category).where(Category.name.ilike(new_name), Category.id != cat.id))
            if dup.scalar_one_or_none():
                raise HTTPException(status_code=409, detail=f"Category '{new_name}' already exists.")
        cat.name = new_name

    if payload.slug is not None:
        new_slug = payload.slug.strip().lower()
        if new_slug != cat.slug:
            dup = await db.execute(select(Category).where(Category.slug == new_slug, Category.id != cat.id))
            if dup.scalar_one_or_none():
                raise HTTPException(status_code=409, detail=f"Category slug '{new_slug}' already exists.")
        cat.slug = new_slug

    if payload.icon_url is not None:
        cat.icon_url = payload.icon_url.strip() if payload.icon_url else None
    if payload.description is not None:
        cat.description = payload.description.strip() if payload.description else None
    if payload.sort_order is not None:
        cat.sort_order = payload.sort_order
    if payload.is_active is not None:
        cat.is_active = payload.is_active

    await db.commit()
    await db.refresh(cat)

    return {
        "id": str(cat.id),
        "name": cat.name,
        "slug": cat.slug,
        "icon_url": cat.icon_url,
        "description": cat.description,
        "sort_order": cat.sort_order,
        "is_active": cat.is_active,
        "message": "Category updated successfully.",
    }


@router.patch("/categories/{category_id}/toggle-status")
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def toggle_admin_category_status(
    request: Request,
    category_id: str,
    current_user: AdminUser,
    db: DBSession,
):
    """Toggle active/inactive status of a category."""
    result = await db.execute(select(Category).where(Category.id == uuid.UUID(category_id)))
    cat = result.scalar_one_or_none()
    if not cat:
        raise HTTPException(status_code=404, detail="Category not found.")

    cat.is_active = not cat.is_active
    await db.commit()
    await db.refresh(cat)

    status_str = "activated" if cat.is_active else "deactivated"
    return {
        "id": str(cat.id),
        "name": cat.name,
        "is_active": cat.is_active,
        "message": f"Category '{cat.name}' has been {status_str}.",
    }


@router.delete("/categories/{category_id}")
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def delete_admin_category(
    request: Request,
    category_id: str,
    current_user: AdminUser,
    db: DBSession,
):
    """Delete a category if no machines are currently attached."""
    result = await db.execute(select(Category).where(Category.id == uuid.UUID(category_id)))
    cat = result.scalar_one_or_none()
    if not cat:
        raise HTTPException(status_code=404, detail="Category not found.")

    # Check for linked machines
    machine_count = (await db.execute(
        select(func.count(Machine.id)).where(Machine.category_id == cat.id)
    )).scalar() or 0

    if machine_count > 0:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot delete category '{cat.name}' because {machine_count} machine listing(s) are attached to it. Please deactivate the category or reassign listings first.",
        )

    await db.delete(cat)
    await db.commit()

    return {"message": f"Category '{cat.name}' has been deleted."}



class AdminTestEmailPayload(BaseModel):
    to_email: str
    provider: Optional[str] = None


@router.post("/email/test")
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def admin_test_email(
    request: Request,
    payload: AdminTestEmailPayload,
    admin: AdminUser,
):
    """Admin diagnostic endpoint to test email delivery and return debug info."""
    from app.services.email_service import send_test_email, get_from_email_for_provider
    success, detail = await asyncio.to_thread(send_test_email, payload.to_email, payload.provider)
    from_email = get_from_email_for_provider(payload.provider, dispatch_result=detail)
    return {
        "success": success,
        "detail": detail,
        "configured_provider": settings.EMAIL_PROVIDER,
        "has_resend_key": bool(settings.RESEND_API_KEY),
        "has_brevo_key": bool(getattr(settings, "BREVO_API_KEY", "")),
        "has_smtp_user": bool(settings.SMTP_USER),
        "from_email": from_email,
        "reply_to": settings.EMAIL_REPLY_TO,
        "info_email": settings.INFO_EMAIL,
        "marketing_email": settings.MARKETING_EMAIL,
    }


def _serialize_admin_enquiry(e: Enquiry) -> Dict[str, Any]:
    return {
        "id": str(e.id),
        "enquiry_number": e.enquiry_number,
        "requirement_type": e.requirement_type.value if hasattr(e.requirement_type, "value") else str(e.requirement_type),
        "status": e.status.value if hasattr(e.status, "value") else str(e.status),
        "machine_id": str(e.machine_id) if e.machine_id else None,
        "machine_title": e.machine.title if e.machine else "General Equipment Procurement",
        "customer_id": str(e.customer_id) if e.customer_id else None,
        "customer_name": e.customer.full_name if e.customer else (e.customer_company or "Unknown Customer"),
        "customer_email": e.customer.email if e.customer else None,
        "customer_phone": e.customer.phone if e.customer else None,
        "customer_company": e.customer_company,
        "vendor_id": str(e.vendor_id) if e.vendor_id else None,
        "vendor_name": e.vendor.full_name if e.vendor else "Platform Sourcing",
        "vendor_email": e.vendor.email if e.vendor else None,
        "vendor_phone": e.vendor.phone if e.vendor else None,
        "location_of_use": e.location_of_use,
        "pincode": getattr(e, "pincode", None),
        "required_from": str(e.required_from) if e.required_from else None,
        "duration_unit": getattr(e, "duration_unit", None),
        "duration_value": getattr(e, "duration_value", None),
        "required_duration_days": e.required_duration_days,
        "message": e.message,
        "created_at": e.created_at.isoformat() if e.created_at else None,
    }


@router.get("/enquiries")
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def admin_list_enquiries(
    request: Request,
    admin: AdminUser,
    db: DBSession,
    status_filter: Optional[str] = Query(None, alias="status"),
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=100),
):
    """List platform enquiries for admin monitoring with bounded pagination."""
    stmt = (
        select(Enquiry)
        .options(
            joinedload(Enquiry.machine),
            joinedload(Enquiry.customer),
            joinedload(Enquiry.vendor),
        )
        .order_by(Enquiry.created_at.desc(), Enquiry.id.desc())
    )
    if status_filter:
        try:
            status_enum = EnquiryStatus(status_filter)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid status filter.")
        stmt = stmt.where(Enquiry.status == status_enum)

    stmt = stmt.offset((page - 1) * per_page).limit(per_page)
    result = await db.execute(stmt)
    enquiries = result.unique().scalars().all()
    return [_serialize_admin_enquiry(e) for e in enquiries]


@router.get("/enquiries/{enquiry_id}")
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def admin_get_enquiry(
    enquiry_id: str,
    request: Request,
    admin: AdminUser,
    db: DBSession,
):
    """Fetch full details, messages, and negotiation history for an enquiry (admin view)."""
    from app.routers.enquiries import extract_listed_rates

    try:
        enquiry_uuid = uuid.UUID(enquiry_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid enquiry ID format.")

    result = await db.execute(
        select(Enquiry)
        .options(
            selectinload(Enquiry.messages),
            joinedload(Enquiry.machine),
            joinedload(Enquiry.customer),
            joinedload(Enquiry.vendor),
        )
        .where(Enquiry.id == enquiry_uuid)
    )
    enquiry = result.unique().scalar_one_or_none()
    if not enquiry:
        raise HTTPException(status_code=404, detail="Enquiry not found.")

    base = _serialize_admin_enquiry(enquiry)
    base["listed_rates"] = extract_listed_rates(enquiry.machine)
    base["negotiation_offers"] = getattr(enquiry, "negotiation_offers", None) or []
    base["messages"] = [
        {
            "id": str(m.id),
            "sender_id": str(m.sender_id),
            "sender_role": (
                "customer"
                if str(m.sender_id) == str(enquiry.customer_id)
                else "vendor"
                if str(m.sender_id) == str(enquiry.vendor_id)
                else "admin"
            ),
            "message_text": m.message_text,
            "created_at": m.created_at.isoformat() if m.created_at else None,
        }
        for m in sorted(enquiry.messages, key=lambda x: x.created_at)
    ]
    return base


class AdminEnquiryEmailRequest(BaseModel):
    recipient: Literal["customer", "vendor", "both", "custom"] = "customer"
    custom_email: Optional[EmailStr] = None
    subject: str = Field(..., min_length=3, max_length=200)
    message: str = Field(..., min_length=5, max_length=5000)
    update_status: Optional[Literal["pending", "replied", "closed"]] = None


class AdminEnquiryStatusRequest(BaseModel):
    status: Literal["pending", "replied", "closed"]


@router.post("/enquiries/{enquiry_id}/send-email")
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def admin_send_enquiry_email(
    enquiry_id: str,
    request: Request,
    payload: AdminEnquiryEmailRequest,
    admin: AdminUser,
    db: DBSession,
):
    """Send an immediate follow-up / notification email for an enquiry and report real delivery status."""
    from app.services.email_service import send_admin_enquiry_followup_email, is_deliverable_email

    try:
        enquiry_uuid = uuid.UUID(enquiry_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid enquiry ID format.")

    result = await db.execute(
        select(Enquiry)
        .options(
            joinedload(Enquiry.machine),
            joinedload(Enquiry.customer),
            joinedload(Enquiry.vendor),
        )
        .where(Enquiry.id == enquiry_uuid)
    )
    enquiry = result.unique().scalar_one_or_none()
    if not enquiry:
        raise HTTPException(status_code=404, detail="Enquiry not found.")

    base_origin = settings.effective_frontend_url or (
        settings.ALLOWED_ORIGINS.split(",")[0].strip() if settings.ALLOWED_ORIGINS else "http://localhost:3000"
    )
    machine_title = enquiry.machine.title if enquiry.machine else "General Equipment Procurement"

    targets: List[tuple[str, str, str]] = []
    if payload.recipient in ("customer", "both"):
        if enquiry.customer and enquiry.customer.email:
            role_val = enquiry.customer.role.value if hasattr(enquiry.customer.role, "value") else str(enquiry.customer.role)
            dash_role = "broker" if role_val == "broker" else "customer"
            targets.append((
                enquiry.customer.email,
                enquiry.customer.full_name or "Customer",
                f"{base_origin}/dashboard/{dash_role}/enquiries/{enquiry.id}",
            ))
    if payload.recipient in ("vendor", "both"):
        if enquiry.vendor and enquiry.vendor.email:
            targets.append((
                enquiry.vendor.email,
                enquiry.vendor.full_name or "Vendor Partner",
                f"{base_origin}/dashboard/vendor/enquiries/{enquiry.id}",
            ))
    if payload.recipient == "custom":
        if not payload.custom_email:
            raise HTTPException(status_code=400, detail="Please enter a custom email address.")
        targets.append((
            str(payload.custom_email).strip(),
            "Partner",
            f"{base_origin}/admin/enquiries/{enquiry.id}",
        ))

    if not targets:
        raise HTTPException(status_code=400, detail="No recipient email address found for the selected target.")

    sent_to: List[str] = []
    failed: List[Dict[str, str]] = []
    providers: List[str] = []

    for rec_email, rec_name, thread_url in targets:
        if not is_deliverable_email(rec_email):
            failed.append({
                "email": rec_email,
                "reason": "Test/reserved domain (.test/.invalid) cannot receive real emails.",
            })
            continue
        ok, prov = await asyncio.to_thread(
            send_admin_enquiry_followup_email,
            rec_email,
            rec_name,
            payload.subject.strip(),
            payload.message.strip(),
            machine_title,
            thread_url,
            enquiry_number=enquiry.enquiry_number,
        )
        if ok:
            sent_to.append(rec_email)
            if prov:
                providers.append(prov)
        else:
            failed.append({
                "email": rec_email,
                "reason": "Email provider dispatch failed. Verify Resend/SMTP settings in Admin or Render logs.",
            })

    if sent_to and payload.update_status:
        enquiry.status = EnquiryStatus(payload.update_status)
        await db.commit()

    if not sent_to:
        reason_text = "; ".join(f"{f['email']}: {f['reason']}" for f in failed)
        raise HTTPException(status_code=400, detail=f"Email not sent — {reason_text}")

    return {
        "success": True,
        "sent_to": sent_to,
        "failed": failed,
        "provider": providers[0] if providers else None,
        "status": enquiry.status.value if hasattr(enquiry.status, "value") else str(enquiry.status),
    }


@router.patch("/enquiries/{enquiry_id}/status")
@limiter.limit(settings.RATE_LIMIT_ADMIN, key_func=get_authenticated_user_key)
async def admin_update_enquiry_status(
    enquiry_id: str,
    request: Request,
    payload: AdminEnquiryStatusRequest,
    admin: AdminUser,
    db: DBSession,
):
    """Allow admins to update an enquiry's status."""
    try:
        enquiry_uuid = uuid.UUID(enquiry_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid enquiry ID format.")

    result = await db.execute(select(Enquiry).where(Enquiry.id == enquiry_uuid))
    enquiry = result.scalar_one_or_none()
    if not enquiry:
        raise HTTPException(status_code=404, detail="Enquiry not found.")

    enquiry.status = EnquiryStatus(payload.status)
    await db.commit()
    return {"id": str(enquiry.id), "status": payload.status}
