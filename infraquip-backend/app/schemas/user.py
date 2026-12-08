"""
Pydantic schemas for User, Auth, and Profiles
"""
from datetime import datetime
from typing import Optional, Literal
from pydantic import BaseModel, EmailStr, Field, field_validator
from uuid import UUID
from app.models.user import UserRole


# ── Request Schemas ───────────────────────────────────────────

class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(min_length=2, max_length=200)
    role: UserRole = UserRole.customer
    phone: Optional[str] = Field(None, pattern=r"^\+?[1-9]\d{9,14}$")

    @field_validator("password")
    @classmethod
    def password_strength(cls, v: str) -> str:
        if not any(c.isupper() for c in v):
            raise ValueError("Password must contain at least one uppercase letter")
        if not any(c.isdigit() for c in v):
            raise ValueError("Password must contain at least one number")
        return v


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class VerifyOtpRequest(BaseModel):
    email: EmailStr
    otp: str = Field(pattern=r"^\d{6}$", description="6-digit numeric OTP")


class ResetPasswordRequest(BaseModel):
    email: EmailStr
    otp: str = Field(pattern=r"^\d{6}$", description="6-digit numeric OTP")
    new_password: str = Field(min_length=8, max_length=128)
    confirm_password: Optional[str] = None


# ── Response Schemas ──────────────────────────────────────────

class VendorProfileResponse(BaseModel):
    id: UUID
    company_name: str
    gstin: Optional[str] = None
    business_type: Optional[str] = None
    description: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    profile_photo_url: Optional[str] = None
    is_verified: bool
    response_rate: Optional[int] = None
    member_since: datetime
    total_views: int

    model_config = {"from_attributes": True}


class CustomerProfileResponse(BaseModel):
    id: UUID
    company_name: Optional[str] = None
    designation: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None

    model_config = {"from_attributes": True}


class BrokerProfileResponse(BaseModel):
    id: UUID
    company_name: Optional[str] = None
    gstin: Optional[str] = None
    pan: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    description: Optional[str] = None
    member_since: datetime

    model_config = {"from_attributes": True}


class SubscriptionSummaryResponse(BaseModel):
    plan_code: str
    plan_name: str
    status: str
    current_period_end: Optional[datetime] = None
    active_listing_limit: Optional[int] = None
    enquiry_limit_monthly: Optional[int] = None


class UserResponse(BaseModel):
    id: UUID
    email: str
    phone: Optional[str] = None
    full_name: str
    avatar_url: Optional[str] = None
    role: UserRole
    company_id: Optional[UUID] = None
    is_company_primary: bool = True
    company_approved: bool = True
    is_verified: bool
    is_banned: bool
    must_change_password: bool = False
    temp_password_expires_at: Optional[datetime] = None
    dark_mode_preference: str
    text_size_preference: str
    created_at: datetime
    updated_at: datetime
    vendor_profile: Optional[VendorProfileResponse] = None
    customer_profile: Optional[CustomerProfileResponse] = None
    broker_profile: Optional[BrokerProfileResponse] = None

    model_config = {"from_attributes": True}


# ── Update Schemas ────────────────────────────────────────────

class UpdateVendorProfileRequest(BaseModel):
    company_name: Optional[str] = Field(None, min_length=2, max_length=300)
    gstin: Optional[str] = Field(None, max_length=20)
    pan: Optional[str] = Field(None, max_length=15)
    business_type: Optional[str] = None
    description: Optional[str] = Field(None, max_length=2000)
    city: Optional[str] = Field(None, max_length=100)
    state: Optional[str] = Field(None, max_length=100)

    @field_validator("gstin", mode="before")
    @classmethod
    def check_vendor_gstin(cls, v: Optional[str]) -> Optional[str]:
        if v is None or not str(v).strip():
            return None
        from app.services.gst_service import validate_gstin, normalize_identifier
        cleaned = normalize_identifier(str(v))
        ok, err = validate_gstin(cleaned or "")
        if not ok:
            raise ValueError(err or "Invalid GSTIN format.")
        return cleaned

    @field_validator("pan", mode="before")
    @classmethod
    def check_vendor_pan(cls, v: Optional[str]) -> Optional[str]:
        if v is None or not str(v).strip():
            return None
        from app.services.gst_service import validate_pan, normalize_identifier
        cleaned = normalize_identifier(str(v))
        ok, err = validate_pan(cleaned or "")
        if not ok:
            raise ValueError(err or "Invalid PAN format.")
        return cleaned


class UpdateCustomerProfileRequest(BaseModel):
    company_name: Optional[str] = Field(None, max_length=300)
    designation: Optional[str] = Field(None, max_length=200)
    city: Optional[str] = Field(None, max_length=100)
    state: Optional[str] = Field(None, max_length=100)


class UpdateBrokerProfileRequest(BaseModel):
    company_name: Optional[str] = Field(None, min_length=2, max_length=300)
    gstin: Optional[str] = Field(None, max_length=20)
    pan: Optional[str] = Field(None, max_length=15)
    city: Optional[str] = Field(None, max_length=100)
    state: Optional[str] = Field(None, max_length=100)
    description: Optional[str] = Field(None, max_length=2000)

    @field_validator("gstin", mode="before")
    @classmethod
    def check_broker_gstin(cls, v: Optional[str]) -> Optional[str]:
        if v is None or not str(v).strip():
            return None
        from app.services.gst_service import validate_gstin, normalize_identifier
        cleaned = normalize_identifier(str(v))
        ok, err = validate_gstin(cleaned or "")
        if not ok:
            raise ValueError(err or "Invalid GSTIN format.")
        return cleaned

    @field_validator("pan", mode="before")
    @classmethod
    def check_broker_pan(cls, v: Optional[str]) -> Optional[str]:
        if v is None or not str(v).strip():
            return None
        from app.services.gst_service import validate_pan, normalize_identifier
        cleaned = normalize_identifier(str(v))
        ok, err = validate_pan(cleaned or "")
        if not ok:
            raise ValueError(err or "Invalid PAN format.")
        return cleaned


class UpdateUserPreferencesRequest(BaseModel):
    dark_mode_preference: Optional[Literal["system", "dark", "light"]] = None
    text_size_preference: Optional[Literal["sm", "base", "lg", "xl"]] = None
    full_name: Optional[str] = Field(None, min_length=2, max_length=200)
    phone: Optional[str] = Field(None, pattern=r"^\+?[1-9]\d{9,14}$")
