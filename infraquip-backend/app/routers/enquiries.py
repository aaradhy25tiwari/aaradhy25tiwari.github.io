"""
Enquiries Router — Customer creates enquiry, both parties message
"""
import uuid
import re
import math
import secrets
import string
import logging
from typing import Optional, List, Union, Literal
from datetime import datetime, date, timezone
from fastapi import APIRouter, HTTPException, status, BackgroundTasks, Request
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload, joinedload
from pydantic import BaseModel, Field, field_validator

from app.deps import CurrentUser, OptionalUser, DBSession
from app.models.user import UserRole
from app.models.machine import Machine, MachineStatus
from app.models.enquiry import Enquiry, EnquiryMessage, EnquiryStatus, RequirementType
from app.services.email_service import (
    send_enquiry_received_email,
    send_enquiry_customer_confirmation_email,
    send_enquiry_reply_email,
)
from app.core.rate_limiter import limiter, get_authenticated_user_key
from app.config import settings

logger = logging.getLogger(__name__)

router = APIRouter()

_PHONE_PATTERN = re.compile(r"(?:\+?\d[\d\s\-\(\)]{7,15}\d)")
_EMAIL_PATTERN = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")


def sanitize_contact_info(text: str) -> str:
    """Block/mask direct phone numbers and emails inside enquiry chat messages to preserve marketplace privacy."""
    cleaned = _EMAIL_PATTERN.sub("[email hidden — use InfraQuip thread]", text)

    def _mask_phone(match: re.Match) -> str:
        digits = re.sub(r"\D", "", match.group(0))
        if len(digits) >= 10:
            return "[contact number hidden — use InfraQuip thread]"
        return match.group(0)

    return _PHONE_PATTERN.sub(_mask_phone, cleaned)


def extract_listed_rates(machine) -> Optional[dict]:
    if not machine:
        return None
    return {
        "rental_price_hourly": float(machine.rental_price_hourly) if machine.rental_price_hourly is not None else None,
        "rental_price_daily": float(machine.rental_price_daily) if machine.rental_price_daily is not None else None,
        "rental_price_weekly": float(machine.rental_price_weekly) if machine.rental_price_weekly is not None else None,
        "rental_price_monthly": float(machine.rental_price_monthly) if machine.rental_price_monthly is not None else None,
        "purchase_price": float(machine.purchase_price) if machine.purchase_price is not None else None,
        "contact_for_price": bool(machine.contact_for_price),
        "is_negotiable": bool(getattr(machine, "is_negotiable", False)),
        "rental_term_sheet": getattr(machine, "rental_term_sheet", None),
        "sale_term_sheet": getattr(machine, "sale_term_sheet", None),
    }


def _generate_enquiry_number() -> str:
    """Generate a unique human-readable enquiry reference number (e.g., ENQ-20261118-K4X92)."""
    date_part = datetime.utcnow().strftime("%Y%m%d")
    rand_part = "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(5))
    return f"ENQ-{date_part}-{rand_part}"


def _queue_reply_email(
    background_tasks: BackgroundTasks,
    enquiry: Enquiry,
    sender,
    is_sender_vendor: bool,
    message_preview: str,
    sender_fallback_name: Optional[str] = None,
) -> None:
    """Queue an automated reply/offer email notification to the enquiry counterparty."""
    recipient = enquiry.customer if is_sender_vendor else enquiry.vendor
    if not recipient or not recipient.email:
        return
    base_origin = settings.effective_frontend_url or (
        settings.ALLOWED_ORIGINS.split(",")[0].strip() if settings.ALLOWED_ORIGINS else "http://localhost:3000"
    )
    role_val = recipient.role.value if hasattr(recipient.role, "value") else str(recipient.role)
    dash_role = "vendor" if role_val == "vendor" else ("broker" if role_val == "broker" else "customer")
    thread_url = f"{base_origin}/dashboard/{dash_role}/enquiries/{enquiry.id}"
    fallback_sender = sender_fallback_name or ("Vendor Partner" if is_sender_vendor else "Customer")
    background_tasks.add_task(
        send_enquiry_reply_email,
        recipient.email,
        recipient.full_name or "Partner",
        sender.full_name or fallback_sender,
        enquiry.machine.title if enquiry.machine else "Equipment Enquiry",
        message_preview,
        thread_url,
        enquiry_number=enquiry.enquiry_number,
    )


class EnquiryCreateRequest(BaseModel):
    machine_id: Optional[str] = None  # None for general (no machine) enquiry
    vendor_id: Optional[str] = None
    requirement_type: str = "rent"  # rent | buy
    customer_company: Optional[str] = Field(None, max_length=300)
    required_from: Optional[str] = None  # ISO date string
    duration_unit: Optional[str] = Field(None, max_length=20)
    duration_value: Optional[int] = Field(None, ge=1)
    required_duration_days: Optional[int] = Field(None, ge=1)
    location_of_use: Optional[str] = Field(None, max_length=200)
    pincode: Optional[str] = Field(None, max_length=20)
    message: Optional[str] = Field(None, max_length=2000)


class BuyRequestCreate(BaseModel):
    category: str = Field(..., min_length=2, max_length=100)
    make: Optional[str] = Field(None, max_length=100)
    model: Optional[str] = Field(None, max_length=100)
    condition_preference: Optional[str] = Field("any", max_length=50)  # new | used | any
    year_min: Optional[int] = None
    budget_range: Optional[str] = Field(None, max_length=100)
    delivery_city: str = Field(..., min_length=2, max_length=100)
    delivery_state: Optional[str] = Field(None, max_length=100)
    timeline: Optional[str] = Field(None, max_length=100)
    financing_needed: bool = False
    inspection_needed: bool = True
    transport_needed: bool = False
    full_name: str = Field(..., min_length=2, max_length=200)
    phone: str = Field(..., min_length=10, max_length=20)
    email: str = Field(..., max_length=255)
    company_name: Optional[str] = Field(None, max_length=300)
    additional_notes: Optional[str] = Field(None, max_length=2000)


class MessageCreateRequest(BaseModel):
    message_text: str = Field(min_length=1, max_length=2000)


class CounterOfferCreateRequest(BaseModel):
    proposed_rate: float = Field(gt=0, le=1_000_000_000, allow_inf_nan=False)
    rate_unit: Literal["hourly", "daily", "weekly", "monthly", "sale"] = "daily"
    duration_value: Optional[int] = Field(None, ge=1)
    duration_unit: Optional[str] = Field(None, max_length=20)
    terms_note: Optional[str] = Field(None, max_length=1000)

    @field_validator("proposed_rate")
    @classmethod
    def check_proposed_rate_finite(cls, v: float) -> float:
        if not math.isfinite(v) or v <= 0 or v > 1_000_000_000:
            raise ValueError("proposed_rate must be finite, greater than 0, and at most 1,000,000,000.")
        return v


class CounterOfferRespondRequest(BaseModel):
    action: Literal["accept", "reject"]


# ── POST /enquiries ────────────────────────────────────────────
@router.post("", status_code=status.HTTP_201_CREATED)
@limiter.limit(settings.RATE_LIMIT_AUTHENTICATED, key_func=get_authenticated_user_key)
async def create_enquiry(
    request: Request,
    payload: EnquiryCreateRequest,
    current_user: CurrentUser,
    db: DBSession,
    background_tasks: BackgroundTasks,
):
    """Customer submits an enquiry. Vendor receives email notification."""
    if current_user.role == UserRole.vendor:
        raise HTTPException(status_code=403, detail="Vendors cannot send enquiries.")

    # Validate machine exists (if provided)
    machine = None
    machine_uuid = None
    if payload.machine_id:
        try:
            machine_uuid = payload.machine_id if isinstance(payload.machine_id, uuid.UUID) else uuid.UUID(str(payload.machine_id))
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="Invalid machine_id format.")

        machine_result = await db.execute(
            select(Machine).where(
                Machine.id == machine_uuid,
                Machine.status == MachineStatus.approved,
            )
        )
        machine = machine_result.scalar_one_or_none()
        if not machine:
            raise HTTPException(status_code=404, detail="Listing not found.")

    # Serialize monthly enquiry count and insertion per customer
    from app.models.user import User
    await db.execute(
        select(User.id).where(User.id == current_user.id).with_for_update()
    )

    # Check monthly enquiry limit from subscription
    from app.models.subscription import Subscription
    from sqlalchemy import func
    from sqlalchemy.orm import selectinload
    sub_result = await db.execute(
        select(Subscription)
        .options(selectinload(Subscription.plan))
        .where(Subscription.user_id == current_user.id, Subscription.status == "active")
        .order_by(Subscription.created_at.desc())
        .limit(1)
    )
    sub = sub_result.scalar_one_or_none()

    if sub and sub.plan and sub.plan.enquiry_limit_monthly:
        start_of_month = datetime.utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        count_result = await db.execute(
            select(func.count(Enquiry.id)).where(
                Enquiry.customer_id == current_user.id,
                Enquiry.created_at >= start_of_month,
            )
        )
        monthly_count = count_result.scalar() or 0
        if monthly_count >= sub.plan.enquiry_limit_monthly:
            raise HTTPException(
                status_code=403,
                detail=f"You've reached your monthly enquiry limit ({sub.plan.enquiry_limit_monthly}). Upgrade your plan.",
            )

    # Assign vendor id:
    # 1. If enquiring about a machine, always route to the machine's actual vendor
    # 2. Otherwise try payload.vendor_id if a valid UUID
    # 3. Fallback to admin or current user
    vendor_uuid = None
    if machine and machine.vendor_id:
        vendor_uuid = machine.vendor_id
    elif payload.vendor_id:
        if isinstance(payload.vendor_id, uuid.UUID):
            vendor_uuid = payload.vendor_id
        else:
            try:
                vendor_uuid = uuid.UUID(str(payload.vendor_id))
            except (ValueError, TypeError):
                vendor_uuid = None

    if not vendor_uuid:
        from app.models.user import User
        admin_res = await db.execute(select(User).where(User.role == UserRole.admin).order_by(User.created_at.asc()).limit(1))
        admin = admin_res.scalar_one_or_none()
        vendor_uuid = admin.id if admin else current_user.id

    # Resolve company name: prefer payload, fallback to profile from login details
    customer_company = (payload.customer_company or "").strip() or None
    if not customer_company and current_user:
        from app.models.user import CustomerProfile, BrokerProfile, VendorProfile
        if current_user.role == UserRole.customer:
            c_res = await db.execute(select(CustomerProfile.company_name).where(CustomerProfile.user_id == current_user.id))
            customer_company = c_res.scalar_one_or_none()
        elif current_user.role == UserRole.broker:
            b_res = await db.execute(select(BrokerProfile.company_name).where(BrokerProfile.user_id == current_user.id))
            customer_company = b_res.scalar_one_or_none()
        elif current_user.role == UserRole.vendor:
            v_res = await db.execute(select(VendorProfile.company_name).where(VendorProfile.user_id == current_user.id))
            customer_company = v_res.scalar_one_or_none()

    # Calculate required duration in days normalized from duration_value and duration_unit
    duration_days = payload.required_duration_days
    if payload.duration_value is not None:
        unit = (payload.duration_unit or "days").lower()
        multiplier = 30 if unit == "months" else 7 if unit == "weeks" else 1
        duration_days = payload.duration_value * multiplier

    # Parse required_from date safely for asyncpg
    req_date = None
    if payload.required_from:
        if isinstance(payload.required_from, date):
            req_date = payload.required_from
        elif isinstance(payload.required_from, str) and payload.required_from.strip():
            try:
                req_date = date.fromisoformat(payload.required_from.strip()[:10])
            except ValueError:
                req_date = None

    # Parse requirement_type safely
    req_type = RequirementType.rent
    if payload.requirement_type:
        try:
            req_type = RequirementType(payload.requirement_type.lower())
        except ValueError:
            req_type = RequirementType.rent

    # Allocate unique enquiry_number and insert using savepoint to recover from collision
    enquiry = None
    for _ in range(5):
        candidate = _generate_enquiry_number()
        try:
            async with db.begin_nested():
                enquiry = Enquiry(
                    id=uuid.uuid4(),
                    enquiry_number=candidate,
                    customer_id=current_user.id,
                    vendor_id=vendor_uuid,
                    machine_id=machine_uuid,
                    requirement_type=req_type,
                    customer_company=customer_company,
                    required_from=req_date,
                    duration_unit=payload.duration_unit,
                    duration_value=payload.duration_value,
                    required_duration_days=duration_days,
                    location_of_use=payload.location_of_use,
                    pincode=payload.pincode,
                    message=sanitize_contact_info(payload.message) if payload.message else None,
                    status=EnquiryStatus.pending,
                )
                db.add(enquiry)
                await db.flush()
            # Successfully flushed with candidate number
            break
        except IntegrityError as ie:
            orig = getattr(ie, "orig", None)
            constraint_name = getattr(orig, "constraint_name", None)
            if not constraint_name and hasattr(orig, "__cause__") and orig.__cause__:
                constraint_name = getattr(orig.__cause__, "constraint_name", None)

            if constraint_name == "idx_enquiries_enquiry_number":
                logger.warning(
                    f"Enquiry number collision on constraint '{constraint_name}' for candidate {candidate}, "
                    "retrying with savepoint rollback..."
                )
                enquiry = None
                continue
            raise

    if not enquiry:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not generate unique enquiry number. Please try again.",
        )

    # Increment enquiries count on machine only once for valid inserted enquiry
    if machine:
        await db.execute(
            update(Machine).where(Machine.id == machine.id)
            .values(enquiries_count=Machine.enquiries_count + 1)
        )

    try:
        await db.commit()
    except Exception as exc:
        await db.rollback()
        logger.exception(f"Failed to commit enquiry to database: {exc}")
        err_msg = str(exc)
        if "column" in err_msg.lower() and ("does not exist" in err_msg.lower() or "undefined" in err_msg.lower()):
            raise HTTPException(
                status_code=500,
                detail="Database schema updating. Please run 'alembic upgrade head' in backend.",
            )
        raise HTTPException(
            status_code=500,
            detail=f"Database error while saving enquiry: {err_msg[:120]}",
        )

    # Send email notifications to vendor and customer in background
    from app.models.user import User
    from app.services.notification_service import create_notification, NotificationType
    base_origin = settings.effective_frontend_url or (
        settings.ALLOWED_ORIGINS.split(",")[0].strip() if settings.ALLOWED_ORIGINS else "http://localhost:3000"
    )
    machine_title = machine.title if machine else "General Enquiry"

    vendor_result = await db.execute(select(User).where(User.id == vendor_uuid))
    vendor = vendor_result.scalar_one_or_none()
    if vendor:
        try:
            async with db.begin_nested():
                await create_notification(
                    db,
                    user_id=vendor.id,
                    type=NotificationType.enquiry,
                    title=f"New Enquiry [{enquiry.enquiry_number}]",
                    body=f"{current_user.full_name} enquired about {machine_title}",
                    link=f"/dashboard/vendor/enquiries/{str(enquiry.id)}",
                )
            await db.commit()
        except Exception as notify_err:
            logger.warning(f"Failed to create vendor enquiry notification: {notify_err}")

        if vendor.email:
            background_tasks.add_task(
                send_enquiry_received_email,
                vendor.email,
                vendor.full_name,
                current_user.full_name,
                machine_title,
                f"{base_origin}/dashboard/vendor/enquiries/{str(enquiry.id)}",
                enquiry_number=enquiry.enquiry_number,
            )

    if current_user.email:
        role_val = current_user.role.value if hasattr(current_user.role, "value") else str(current_user.role)
        dash_role = "broker" if role_val == "broker" else "customer"
        background_tasks.add_task(
            send_enquiry_customer_confirmation_email,
            current_user.email,
            current_user.full_name,
            machine_title,
            f"{base_origin}/dashboard/{dash_role}/enquiries/{str(enquiry.id)}",
            enquiry_number=enquiry.enquiry_number,
        )

    return {
        "id": str(enquiry.id),
        "enquiry_number": enquiry.enquiry_number,
        "message": "Enquiry submitted successfully. The vendor will respond shortly.",
    }


# ── POST /enquiries/buy-request ─────────────────────────────────
@router.post("/buy-request", status_code=status.HTTP_201_CREATED)
async def submit_buy_request(
    request: Request,
    payload: BuyRequestCreate,
    db: DBSession,
    background_tasks: BackgroundTasks,
    optional_user: OptionalUser,
):
    """
    Submit a dedicated equipment buying / procurement request (RFQ).
    Open to both registered customers and guest buyers.
    """
    from app.models.user import User, UserRole
    from app.services.notification_service import create_notification, NotificationType

    # 1. Determine customer ID
    customer_id = None
    if optional_user and optional_user.role != UserRole.vendor:
        customer_id = optional_user.id
    else:
        # Check if user with email exists
        user_result = await db.execute(select(User).where(User.email == payload.email))
        existing_user = user_result.scalar_one_or_none()
        if existing_user:
            customer_id = existing_user.id
        else:
            # Create guest customer record
            guest_customer = User(
                id=uuid.uuid4(),
                email=payload.email,
                full_name=payload.full_name,
                phone=payload.phone,
                role=UserRole.customer,
                is_verified=False,
            )
            db.add(guest_customer)
            await db.flush()
            customer_id = guest_customer.id

    # 2. Assign vendor (Admin / Procurement Desk)
    admin_result = await db.execute(
        select(User).where(User.role == UserRole.admin).order_by(User.created_at.asc()).limit(1)
    )
    admin_user = admin_result.scalar_one_or_none()
    vendor_id = admin_user.id if admin_user else customer_id

    # 3. Format message with all procurement details
    services = []
    if payload.financing_needed:
        services.append("Asset Financing / Equipment Loan Assistance")
    if payload.inspection_needed:
        services.append("100+ Point Certified Physical Inspection Report")
    if payload.transport_needed:
        services.append("Pan-India Transport & Logistics to Site")

    details = [
        "HEAVY EQUIPMENT BUYING SPECIFICATIONS:",
        f"• Category: {payload.category}",
        f"• Preferred Make: {payload.make or 'Any Verified Brand'}",
        f"• Model / Capacity: {payload.model or 'Open to recommendations'}",
        f"• Condition: {payload.condition_preference.title() if payload.condition_preference else 'Any'}",
        f"• Target Year: {payload.year_min or 'Any'}",
        f"• Budget Range: {payload.budget_range or 'Open for quotation'}",
        f"• Delivery Location: {payload.delivery_city}{', ' + payload.delivery_state if payload.delivery_state else ''}",
        f"• Purchase Timeline: {payload.timeline or 'Immediate'}",
        f"• Requested Services: {', '.join(services) if services else 'Standard Machinery Sourcing'}",
        f"• Buyer Name: {payload.full_name}",
        f"• Contact Phone: {payload.phone}",
        f"• Contact Email: {payload.email}",
        f"• Company: {payload.company_name or 'Individual / Contractor'}",
    ]
    if payload.additional_notes:
        details.append(f"• Special Requirements: {payload.additional_notes}")

    enquiry_id = uuid.uuid4()
    enquiry = Enquiry(
        id=enquiry_id,
        customer_id=customer_id,
        vendor_id=vendor_id,
        machine_id=None,
        requirement_type=RequirementType.buy,
        customer_company=payload.company_name,
        location_of_use=f"{payload.delivery_city}{', ' + payload.delivery_state if payload.delivery_state else ''}",
        message="\n".join(details),
        status=EnquiryStatus.pending,
    )
    db.add(enquiry)

    # 4. Notify admin in-app if admin user exists
    if admin_user:
        await create_notification(
            db,
            user_id=admin_user.id,
            type=NotificationType.enquiry,
            title="New Equipment Buying Request",
            body=f"{payload.full_name} wants to buy {payload.category} ({payload.make or ''}) in {payload.delivery_city}",
            link="/admin/enquiries",
        )

    await db.commit()

    reference_id = f"IQ-BUY-{str(enquiry_id).replace('-', '')[:6].upper()}"

    # 5. Background email notifications to admin and buyer
    base_origin = settings.effective_frontend_url or (
        settings.ALLOWED_ORIGINS.split(",")[0].strip() if settings.ALLOWED_ORIGINS else "http://localhost:3000"
    )
    if admin_user and admin_user.email:
        background_tasks.add_task(
            send_enquiry_received_email,
            admin_user.email,
            admin_user.full_name,
            payload.full_name,
            f"Buying Request: {payload.category} ({payload.delivery_city})",
            f"{base_origin}/admin/enquiries/{str(enquiry_id)}",
            enquiry_number=reference_id,
        )
    if payload.email:
        background_tasks.add_task(
            send_enquiry_customer_confirmation_email,
            payload.email,
            payload.full_name,
            f"Buying Request: {payload.category} ({payload.delivery_city})",
            f"{base_origin}/dashboard/customer/enquiries/{str(enquiry_id)}",
            enquiry_number=reference_id,
        )

    return {
        "success": True,
        "reference_id": reference_id,
        "enquiry_id": str(enquiry_id),
        "message": "Equipment procurement request submitted successfully. Our sourcing team will contact you within 2 hours.",
    }


# ── GET /enquiries/{enquiry_id} ────────────────────────────────
@router.get("/{enquiry_id}")
@limiter.limit(settings.RATE_LIMIT_AUTHENTICATED, key_func=get_authenticated_user_key)
async def get_enquiry(request: Request, enquiry_id: str, current_user: CurrentUser, db: DBSession):
    result = await db.execute(
        select(Enquiry)
        .options(selectinload(Enquiry.messages), joinedload(Enquiry.machine))
        .where(Enquiry.id == uuid.UUID(enquiry_id))
    )
    enquiry = result.scalar_one_or_none()
    if not enquiry:
        raise HTTPException(status_code=404, detail="Enquiry not found")

    # Access control — only vendor or customer of this enquiry
    if str(enquiry.customer_id) != str(current_user.id) and str(enquiry.vendor_id) != str(current_user.id):
        raise HTTPException(status_code=403, detail="Access denied")

    # Mark as read if vendor
    if str(enquiry.vendor_id) == str(current_user.id) and not enquiry.is_read_by_vendor:
        enquiry.is_read_by_vendor = True
        await db.commit()

    return {
        "id": str(enquiry.id),
        "enquiry_number": enquiry.enquiry_number,
        "requirement_type": enquiry.requirement_type,
        "customer_company": enquiry.customer_company,
        "required_from": str(enquiry.required_from) if enquiry.required_from else None,
        "duration_unit": getattr(enquiry, "duration_unit", None),
        "duration_value": getattr(enquiry, "duration_value", None),
        "required_duration_days": enquiry.required_duration_days,
        "location_of_use": enquiry.location_of_use,
        "pincode": getattr(enquiry, "pincode", None),
        "message": enquiry.message,
        "status": enquiry.status,
        "created_at": enquiry.created_at.isoformat(),
        "machine_title": enquiry.machine.title if enquiry.machine else None,
        "listed_rates": extract_listed_rates(enquiry.machine),
        "negotiation_offers": getattr(enquiry, "negotiation_offers", None) or [],
        "messages": [
            {
                "id": str(m.id),
                "sender_id": str(m.sender_id),
                "message_text": m.message_text,
                "created_at": m.created_at.isoformat(),
            }
            for m in sorted(enquiry.messages, key=lambda x: x.created_at)
        ],
    }


# ── POST /enquiries/{enquiry_id}/messages ──────────────────────
@router.post("/{enquiry_id}/messages")
@limiter.limit(settings.RATE_LIMIT_AUTHENTICATED, key_func=get_authenticated_user_key)
async def send_message(
    request: Request,
    enquiry_id: str,
    payload: MessageCreateRequest,
    background_tasks: BackgroundTasks,
    current_user: CurrentUser,
    db: DBSession,
):
    result = await db.execute(
        select(Enquiry)
        .options(joinedload(Enquiry.customer), joinedload(Enquiry.vendor), joinedload(Enquiry.machine))
        .where(Enquiry.id == uuid.UUID(enquiry_id))
    )
    enquiry = result.scalar_one_or_none()
    if not enquiry:
        raise HTTPException(status_code=404, detail="Enquiry not found")

    if str(enquiry.customer_id) != str(current_user.id) and str(enquiry.vendor_id) != str(current_user.id):
        raise HTTPException(status_code=403, detail="Access denied")
    if enquiry.status == EnquiryStatus.closed:
        raise HTTPException(status_code=400, detail="Cannot send messages on a closed enquiry.")

    safe_text = sanitize_contact_info(payload.message_text)

    msg = EnquiryMessage(
        id=uuid.uuid4(),
        enquiry_id=enquiry.id,
        sender_id=current_user.id,
        message_text=safe_text,
    )
    db.add(msg)

    # Update enquiry status
    if str(enquiry.vendor_id) == str(current_user.id):
        enquiry.status = EnquiryStatus.replied
    await db.commit()

    # Automate email reply notification to counterparty
    is_sender_vendor = str(enquiry.vendor_id) == str(current_user.id)
    _queue_reply_email(background_tasks, enquiry, current_user, is_sender_vendor, safe_text)

    return {"id": str(msg.id), "message": "Message sent.", "message_text": safe_text}


# ── POST /enquiries/{enquiry_id}/counter-offer ─────────────────
@router.post("/{enquiry_id}/counter-offer", status_code=status.HTTP_201_CREATED)
@limiter.limit(settings.RATE_LIMIT_AUTHENTICATED, key_func=get_authenticated_user_key)
async def submit_counter_offer(
    request: Request,
    enquiry_id: str,
    payload: CounterOfferCreateRequest,
    background_tasks: BackgroundTasks,
    current_user: CurrentUser,
    db: DBSession,
):
    """Submit a structured price / terms counter-offer inside the enquiry negotiation sheet."""
    result = await db.execute(
        select(Enquiry)
        .options(joinedload(Enquiry.customer), joinedload(Enquiry.vendor), joinedload(Enquiry.machine))
        .where(Enquiry.id == uuid.UUID(enquiry_id))
        .with_for_update(of=Enquiry)
    )
    enquiry = result.scalar_one_or_none()
    if not enquiry:
        raise HTTPException(status_code=404, detail="Enquiry not found")

    if str(enquiry.customer_id) != str(current_user.id) and str(enquiry.vendor_id) != str(current_user.id):
        raise HTTPException(status_code=403, detail="Access denied")
    if enquiry.status == EnquiryStatus.closed:
        raise HTTPException(status_code=400, detail="Enquiry is closed.")

    is_vendor = str(enquiry.vendor_id) == str(current_user.id)
    sender_role = "vendor" if is_vendor else "customer"
    safe_note = sanitize_contact_info(payload.terms_note) if payload.terms_note else None

    existing_offers = list(getattr(enquiry, "negotiation_offers", None) or [])
    if any(off.get("status") == "accepted" for off in existing_offers):
        raise HTTPException(status_code=400, detail="An offer on this enquiry has already been accepted.")
    # Mark any previous pending offers as superseded when a new counter offer is submitted
    updated_offers = []
    for off in existing_offers:
        copy_off = dict(off)
        if copy_off.get("status") == "pending":
            copy_off["status"] = "superseded"
        updated_offers.append(copy_off)

    new_offer = {
        "id": str(uuid.uuid4()),
        "sender_id": str(current_user.id),
        "sender_role": sender_role,
        "proposed_rate": float(payload.proposed_rate),
        "rate_unit": payload.rate_unit,
        "duration_value": payload.duration_value or enquiry.duration_value,
        "duration_unit": payload.duration_unit or enquiry.duration_unit,
        "terms_note": safe_note,
        "status": "pending",
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    updated_offers.append(new_offer)
    enquiry.negotiation_offers = updated_offers

    # Log counter offer cleanly in chat thread
    unit_label = "total" if payload.rate_unit == "sale" else f"/{payload.rate_unit}"
    summary_text = f"[Counter Offer — {sender_role.title()}] Proposed ₹{payload.proposed_rate:,.0f}{unit_label}"
    if safe_note:
        summary_text += f" | Terms: {safe_note}"

    db.add(EnquiryMessage(
        id=uuid.uuid4(),
        enquiry_id=enquiry.id,
        sender_id=current_user.id,
        message_text=summary_text,
    ))
    if is_vendor and enquiry.status == EnquiryStatus.pending:
        enquiry.status = EnquiryStatus.replied

    await db.commit()

    _queue_reply_email(
        background_tasks,
        enquiry,
        current_user,
        is_vendor,
        summary_text,
        sender_fallback_name=sender_role.title(),
    )

    return {"offer": new_offer, "negotiation_offers": updated_offers}


# ── PATCH /enquiries/{enquiry_id}/counter-offer/{offer_id} ─────
@router.patch("/{enquiry_id}/counter-offer/{offer_id}")
@limiter.limit(settings.RATE_LIMIT_AUTHENTICATED, key_func=get_authenticated_user_key)
async def respond_counter_offer(
    request: Request,
    enquiry_id: str,
    offer_id: str,
    payload: CounterOfferRespondRequest,
    background_tasks: BackgroundTasks,
    current_user: CurrentUser,
    db: DBSession,
):
    """Accept or reject an active pending counter-offer."""
    result = await db.execute(
        select(Enquiry)
        .options(joinedload(Enquiry.customer), joinedload(Enquiry.vendor), joinedload(Enquiry.machine))
        .where(Enquiry.id == uuid.UUID(enquiry_id))
        .with_for_update(of=Enquiry)
    )
    enquiry = result.scalar_one_or_none()
    if not enquiry:
        raise HTTPException(status_code=404, detail="Enquiry not found")

    if str(enquiry.customer_id) != str(current_user.id) and str(enquiry.vendor_id) != str(current_user.id):
        raise HTTPException(status_code=403, detail="Access denied")
    if enquiry.status == EnquiryStatus.closed:
        raise HTTPException(status_code=400, detail="Enquiry is closed.")

    offers = list(getattr(enquiry, "negotiation_offers", None) or [])
    if payload.action == "accept" and any(o.get("status") == "accepted" for o in offers):
        raise HTTPException(status_code=400, detail="An offer on this enquiry has already been accepted.")
    target_idx = next((i for i, o in enumerate(offers) if o.get("id") == offer_id), None)
    if target_idx is None:
        raise HTTPException(status_code=404, detail="Counter offer not found")

    target_offer = dict(offers[target_idx])
    if target_offer.get("sender_id") == str(current_user.id):
        raise HTTPException(status_code=400, detail="You cannot accept or reject your own counter offer.")
    if target_offer.get("status") != "pending":
        raise HTTPException(status_code=400, detail="Counter offer is no longer pending.")

    new_status = "accepted" if payload.action == "accept" else "rejected"
    target_offer["status"] = new_status
    target_offer["responded_at"] = datetime.now(timezone.utc).isoformat()
    offers[target_idx] = target_offer
    enquiry.negotiation_offers = offers

    is_vendor = str(enquiry.vendor_id) == str(current_user.id)
    if is_vendor:
        enquiry.status = EnquiryStatus.replied
    responder_role = "vendor" if is_vendor else "customer"
    summary_text = f"[Offer {new_status.title()} by {responder_role.title()}] ₹{target_offer['proposed_rate']:,.0f}/{target_offer['rate_unit']}"
    db.add(EnquiryMessage(
        id=uuid.uuid4(),
        enquiry_id=enquiry.id,
        sender_id=current_user.id,
        message_text=summary_text,
    ))
    await db.commit()

    _queue_reply_email(
        background_tasks,
        enquiry,
        current_user,
        is_vendor,
        summary_text,
        sender_fallback_name=responder_role.title(),
    )

    return {"offer": target_offer, "negotiation_offers": offers}
