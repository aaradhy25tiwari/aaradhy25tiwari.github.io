"""
Public Contact & Information Email Router
"""
import asyncio
from typing import Literal, Optional
from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, status
from pydantic import BaseModel, EmailStr, Field

from app.config import settings
from app.core.rate_limiter import limiter
from app.services.email_service import (
    is_deliverable_email,
    send_contact_inquiry_admin_email,
    send_contact_inquiry_confirmation_email,
)

router = APIRouter()


class ContactInquiryRequest(BaseModel):
    full_name: str = Field(..., min_length=2, max_length=150)
    email: EmailStr
    phone: Optional[str] = Field(None, max_length=25)
    topic: Literal["general", "support", "marketing", "sales", "partnership"] = "general"
    subject: str = Field(..., min_length=3, max_length=200)
    message: str = Field(..., min_length=10, max_length=5000)


@router.post("", status_code=status.HTTP_200_OK)
@limiter.limit(settings.RATE_LIMIT_PUBLIC_LEADS)
async def submit_contact_inquiry(
    request: Request,
    payload: ContactInquiryRequest,
    background_tasks: BackgroundTasks,
):
    """Send an informational or support email to info@infraquip.in / marketing@infraquip.in and confirm receipt."""
    sender_email = str(payload.email).strip().lower()
    if not is_deliverable_email(sender_email):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please enter a valid, deliverable email address.",
        )

    if payload.topic in ("marketing", "partnership"):
        target_inbox = settings.MARKETING_EMAIL or "marketing@infraquip.in"
    else:
        target_inbox = settings.INFO_EMAIL or "info@infraquip.in"

    ok, _provider = await asyncio.to_thread(
        send_contact_inquiry_admin_email,
        target_inbox,
        payload.full_name.strip(),
        sender_email,
        payload.phone.strip() if payload.phone else None,
        payload.topic,
        payload.subject.strip(),
        payload.message.strip(),
    )
    if not ok:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Unable to deliver your message right now. Please write directly to {target_inbox}.",
        )

    background_tasks.add_task(
        send_contact_inquiry_confirmation_email,
        sender_email,
        payload.full_name.strip(),
        payload.topic,
        payload.subject.strip(),
        target_inbox,
    )

    return {
        "success": True,
        "routed_to": target_inbox,
        "message": f"Your message has been delivered to {target_inbox}. A confirmation email has been sent to {sender_email}.",
    }
