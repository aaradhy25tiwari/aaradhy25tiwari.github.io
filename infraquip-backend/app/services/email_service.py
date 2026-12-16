"""
Email Service — Supports Resend API, Free SMTP Providers (Gmail, Brevo, Mailgun, SES), and Console fallback
"""
import contextvars
import html as html_lib
import logging
import re
import smtplib
import ssl
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any, Optional
from urllib.parse import urlparse
from app.config import settings

logger = logging.getLogger(__name__)

# Request-local context variable tracking the provider that handled the dispatch
effective_provider_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "effective_provider_var", default=None
)


def is_deliverable_email(email: Optional[str]) -> bool:
    """Return False for dummy/reserved test domains (e.g. .test, .invalid, .localhost) to avoid bounces."""
    if not email or "@" not in email:
        return False
    domain = email.strip().rsplit("@", 1)[-1].lower()
    if not domain or "." not in domain:
        return False
    tld = domain.rsplit(".", 1)[-1]
    return tld not in {"test", "invalid", "localhost"}


def _effective_reply_to(reply_to: str | None = None) -> str:
    candidate = (
        reply_to
        or getattr(settings, "EMAIL_REPLY_TO", "")
        or getattr(settings, "INFO_EMAIL", "")
        or "info@infraquip.in"
    ).strip()
    return candidate


def _send_resend(to: str, subject: str, html: str, reply_to: str | None = None) -> bool:
    """Send via Resend API (HTTPS port 443 — works seamlessly on Render/Cloud)."""
    if not settings.RESEND_API_KEY:
        return False
    try:
        import resend
        resend.api_key = settings.RESEND_API_KEY
        from_email = settings.RESEND_FROM_EMAIL or "noreply@mail.infraquip.in"
        from_name = settings.RESEND_FROM_NAME or "InfraQuip"
        params: dict[str, Any] = {
            "from": f"{from_name} <{from_email}>",
            "to": [to],
            "subject": subject,
            "html": html,
        }
        rt = _effective_reply_to(reply_to)
        if rt:
            params["reply_to"] = rt
        resp = resend.Emails.send(params)
        logger.info(f"Email sent via Resend to {to} (Subject: {subject}, id: {getattr(resp, 'id', resp)})")
        return True
    except Exception as e:
        logger.error(f"Resend email send failed to {to}: {e}")
        return False


def _send_brevo(to: str, subject: str, html: str, reply_to: str | None = None) -> bool:
    """Send via Brevo (Sendinblue) HTTPS API (port 443 — works seamlessly on Render/Cloud)."""
    brevo_key = getattr(settings, "BREVO_API_KEY", "")
    if not brevo_key:
        return False
    try:
        import httpx
        from_email = getattr(settings, "BREVO_FROM_EMAIL", "") or settings.SMTP_FROM_EMAIL or "noreply@mail.infraquip.in"
        from_name = getattr(settings, "BREVO_FROM_NAME", "") or "InfraQuip"
        payload: dict[str, Any] = {
            "sender": {"name": from_name, "email": from_email},
            "to": [{"email": to}],
            "subject": subject,
            "htmlContent": html,
        }
        rt = _effective_reply_to(reply_to)
        if rt:
            payload["replyTo"] = {"email": rt}
        headers = {
            "api-key": brevo_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        resp = httpx.post("https://api.brevo.com/v3/smtp/email", json=payload, headers=headers, timeout=10.0)
        if resp.status_code in (200, 201, 202):
            logger.info(f"Email sent via Brevo to {to} (Subject: {subject})")
            return True
        else:
            logger.error(f"Brevo API error ({resp.status_code}): {resp.text}")
            return False
    except Exception as e:
        logger.error(f"Brevo email send failed to {to}: {e}")
        return False


def _send_smtp(to: str, subject: str, html: str, reply_to: str | None = None) -> bool:
    """Send via standard SMTP (Gmail App Password, Brevo, Mailgun, Amazon SES, etc.)."""
    try:
        from_email = settings.SMTP_FROM_EMAIL or settings.SMTP_USER or "noreply@mail.infraquip.in"
        from_name = settings.SMTP_FROM_NAME or "InfraQuip"
        
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = f"{from_name} <{from_email}>"
        msg["To"] = to
        rt = _effective_reply_to(reply_to)
        if rt:
            msg["Reply-To"] = rt
        
        msg.attach(MIMEText(html, "html"))
        
        ssl_context = ssl.create_default_context()
        if settings.SMTP_PORT == 465:
            server = smtplib.SMTP_SSL(settings.SMTP_HOST, settings.SMTP_PORT, timeout=10, context=ssl_context)
        else:
            server = smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=10)
            if settings.SMTP_USE_TLS:
                server.starttls(context=ssl_context)
                
        if settings.SMTP_USER and settings.SMTP_PASSWORD:
            server.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
            
        server.sendmail(from_email, [to], msg.as_string())
        server.quit()
        logger.info(f"Email sent via SMTP to {to} (Subject: {subject})")
        return True
    except (ConnectionRefusedError, TimeoutError, OSError) as e:
        logger.error(
            f"SMTP email connection failed to {to} ({settings.SMTP_HOST}:{settings.SMTP_PORT}): {e}. "
            "Note: Cloud hosting platforms (like Render free/starter tiers) block outbound SMTP ports 25, 465, and 587. "
            "Use an HTTPS API provider like Resend (RESEND_API_KEY) or Brevo (BREVO_API_KEY) for cloud deployments."
        )
        return False
    except Exception as e:
        logger.error(f"SMTP email send failed to {to}: {e}")
        return False


def _send(to: str, subject: str, html: str, provider: str | None = None, reply_to: str | None = None) -> bool:
    """Dispatches email based on configured provider (Resend, Brevo, SMTP, or console/mock)."""
    active_provider = (provider or settings.EMAIL_PROVIDER).lower()
    
    if active_provider == "console":
        effective_provider_var.set("console")
        logger.info(f"[EMAIL CONSOLE] To: {to} | Subject: {subject}")
        return True

    if not is_deliverable_email(to):
        effective_provider_var.set(None)
        logger.warning(f"Skipping email to non-deliverable address '{to}' (Subject: {subject})")
        return False

    # 1. Resend API (HTTPS port 443 — recommended for Render/Cloud)
    if active_provider in ("resend", "auto") and settings.RESEND_API_KEY:
        if _send_resend(to, subject, html, reply_to=reply_to):
            effective_provider_var.set("resend")
            return True

    # 2. Brevo API (HTTPS port 443 — works seamlessly on Render/Cloud)
    if active_provider in ("brevo", "auto") and getattr(settings, "BREVO_API_KEY", ""):
        if _send_brevo(to, subject, html, reply_to=reply_to):
            effective_provider_var.set("brevo")
            return True

    # 3. SMTP (Works on local dev, but blocked on Render free tier ports 25/465/587)
    if active_provider in ("smtp", "auto") and settings.SMTP_HOST and settings.SMTP_USER:
        if _send_smtp(to, subject, html, reply_to=reply_to):
            effective_provider_var.set("smtp")
            return True

    # 4. Fallback to local console log
    effective_provider_var.set(None)
    logger.warning(
        f"[EMAIL MOCK - NO EMAIL SENT] To: {to} | Subject: {subject} | "
        f"Provider: {active_provider} | Resend configured: {bool(settings.RESEND_API_KEY)} | "
        f"Brevo configured: {bool(getattr(settings, 'BREVO_API_KEY', ''))} | "
        f"SMTP configured: {bool(settings.SMTP_HOST and settings.SMTP_USER)}"
    )
    return False


def _get_email_footer() -> str:
    info_email = html_lib.escape(getattr(settings, "INFO_EMAIL", "") or "info@infraquip.in")
    return f"""
<div style="margin-top: 40px; padding-top: 24px; border-top: 1px solid #e5e7eb; font-size: 11px; color: #9ca3af; line-height: 1.5; text-align: center;">
  <p style="margin: 0 0 4px; font-weight: 600; color: #6b7280;">InfraQuip Technologies India Private Limited</p>
  <p style="margin: 0 0 8px;">Construction Equipment Rental &amp; Sales Platform</p>
  <p style="margin: 0 0 6px;">
    Questions or support? Write to <a href="mailto:{info_email}" style="color: #d97706; text-decoration: none;">{info_email}</a>
  </p>
  <p style="margin: 0;">
    You received this email because of activity associated with your InfraQuip account.
  </p>
</div>
"""


EMAIL_FOOTER = _get_email_footer()


def _is_valid_http_url(val: str) -> bool:
    try:
        p = urlparse(val)
        return p.scheme in ("http", "https") and bool(p.netloc or p.hostname)
    except Exception:
        return False


def _get_base_url() -> str:
    effective = getattr(settings, "effective_frontend_url", "").strip().rstrip("/")
    if _is_valid_http_url(effective):
        return effective
    configured = getattr(settings, "FRONTEND_URL", "").strip().rstrip("/")
    if _is_valid_http_url(configured):
        return configured
    for origin in settings.allowed_origins_list:
        trimmed = origin.strip().rstrip("/")
        if _is_valid_http_url(trimmed) and trimmed.startswith("https://"):
            return trimmed
    for origin in settings.allowed_origins_list:
        trimmed = origin.strip().rstrip("/")
        if _is_valid_http_url(trimmed) and trimmed.startswith("http://"):
            return trimmed
    raise ValueError(
        "Cannot construct actionable email link: no valid absolute frontend origin configured. "
        "Please configure FRONTEND_URL or a valid origin in ALLOWED_ORIGINS."
    )


def send_welcome_email(email: str, full_name: str, role: str) -> bool:
    role_label = {"vendor": "Vendor", "broker": "Broker"}.get(role, "Customer")
    base_url = _get_base_url()
    target_url = f"{base_url}/dashboard/{role}" if role in ["vendor", "broker"] else f"{base_url}/machines"
    safe_name = html_lib.escape(full_name or "Partner")
    
    html = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; max-width: 560px; margin: 0 auto; padding: 40px 20px; color: #1f2937;">
      <div style="text-align: center; margin-bottom: 32px;">
        <h1 style="color: #f59e0b; font-size: 28px; margin: 0; font-weight: 800;">InfraQuip</h1>
        <p style="color: #6b7280; margin: 4px 0 0; font-size: 14px;">Heavy Construction Equipment Marketplace</p>
      </div>
      <h2 style="color: #111827; font-size: 20px; font-weight: 700;">Account Confirmed — Welcome to InfraQuip, {safe_name}! 🎉</h2>
      <p style="color: #4b5563; line-height: 1.6; font-size: 15px;">
        Your <strong>{role_label}</strong> account is now active and your permanent password has been set. You have full access to your dashboard and marketplace features.
      </p>
      <div style="margin: 28px 0; padding: 20px; background: #fef3c7; border-radius: 12px; border: 1px solid #fde68a;">
        <p style="margin: 0; color: #92400e; font-size: 14px; line-height: 1.5;">
          ⚡ <strong>Pro Tip:</strong> {"Add your heavy machines with clear photos and transparent pricing to get high-intent inquiries fast." if role == "vendor" else "Browse machines near your job site and submit direct enquiries."}
        </p>
      </div>
      <div style="text-align: center; margin: 32px 0;">
        <a href="{html_lib.escape(target_url)}"
           style="display: inline-block; background: #f59e0b; color: #111827; padding: 12px 28px; border-radius: 8px; text-decoration: none; font-weight: 700; font-size: 15px;">
          {"Go to Vendor Dashboard" if role == "vendor" else "Browse Equipment"}
        </a>
      </div>
      {_get_email_footer()}
    </div>
    """
    return _send(email, f"Welcome to InfraQuip, {full_name or 'Partner'}!", html)


def send_temporary_password_otp_email(email: str, otp: str, full_name: str | None = None) -> bool:
    """Sent to verify email ownership before issuing a fresh temporary password."""
    greeting = f"Hi {html_lib.escape(full_name)}," if full_name else "Hello,"
    safe_otp = html_lib.escape(otp)
    html = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; max-width: 560px; margin: 0 auto; padding: 40px 20px; color: #1f2937;">
      <div style="text-align: center; margin-bottom: 32px;">
        <h1 style="color: #f59e0b; font-size: 28px; margin: 0; font-weight: 800;">InfraQuip</h1>
        <p style="color: #6b7280; margin: 4px 0 0; font-size: 14px;">Construction Equipment Marketplace</p>
      </div>
      <h2 style="color: #111827; font-size: 20px; font-weight: 700;">Temporary Password Verification Code</h2>
      <p style="color: #4b5563; line-height: 1.6; font-size: 15px;">
        {greeting} we received a request to issue a fresh temporary password for your InfraQuip account. Use the one-time verification code below to verify your identity:
      </p>
      <div style="margin: 28px 0; padding: 24px; background: #111827; border-radius: 14px; text-align: center;">
        <p style="margin: 0 0 8px; color: #9ca3af; font-size: 12px; text-transform: uppercase; letter-spacing: 0.08em;">Verification OTP Code</p>
        <p style="margin: 0; color: #f59e0b; font-size: 36px; font-weight: 800; letter-spacing: 0.25em; font-family: monospace;">{safe_otp}</p>
      </div>
      <div style="margin: 20px 0; padding: 14px 16px; background: #fef3c7; border-left: 4px solid #f59e0b; border-radius: 4px;">
        <p style="margin: 0; color: #92400e; font-size: 13px;">
          ⏱️ This OTP code is valid for <strong>15 minutes</strong>. Do not share this code with anyone.
        </p>
      </div>
      <p style="color: #6b7280; font-size: 13px; line-height: 1.5;">
        If you did not request this temporary password, please ignore this email. Your existing credentials remain untouched.
      </p>
      {_get_email_footer()}
    </div>
    """
    return _send(email, "Your InfraQuip Temporary Password Verification Code", html)

def send_password_reset_otp_email(email: str, otp: str, full_name: str | None = None) -> bool:
    greeting = f"Hi {html_lib.escape(full_name)}," if full_name else "Hello,"
    safe_otp = html_lib.escape(otp)
    html = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; max-width: 560px; margin: 0 auto; padding: 40px 20px; color: #1f2937;">
      <div style="text-align: center; margin-bottom: 32px;">
        <h1 style="color: #f59e0b; font-size: 28px; margin: 0; font-weight: 800;">InfraQuip</h1>
        <p style="color: #6b7280; margin: 4px 0 0; font-size: 14px;">Construction Equipment Marketplace</p>
      </div>
      <h2 style="color: #111827; font-size: 20px; font-weight: 700;">Your Password Reset OTP</h2>
      <p style="color: #4b5563; line-height: 1.6; font-size: 15px;">
        {greeting} we received a request to reset the password for your InfraQuip account. Use the one-time verification code below:
      </p>
      <div style="margin: 28px 0; padding: 24px; background: #111827; border-radius: 14px; text-align: center;">
        <p style="margin: 0 0 8px; color: #9ca3af; font-size: 12px; text-transform: uppercase; letter-spacing: 0.08em;">Verification OTP Code</p>
        <p style="margin: 0; color: #f59e0b; font-size: 36px; font-weight: 800; letter-spacing: 0.25em; font-family: monospace;">{safe_otp}</p>
      </div>
      <div style="margin: 20px 0; padding: 14px 16px; background: #fef3c7; border-left: 4px solid #f59e0b; border-radius: 4px;">
        <p style="margin: 0; color: #92400e; font-size: 13px;">
          ⏱️ This OTP code is valid for <strong>10 minutes</strong>. Do not share this code with anyone.
        </p>
      </div>
      <p style="color: #6b7280; font-size: 13px; line-height: 1.5;">
        If you did not request this verification code, please ignore this email. Your account remains secure.
      </p>
      {_get_email_footer()}
    </div>
    """
    return _send(email, f"Your InfraQuip Password Reset Code: {otp}", html)


def send_password_reset_email(email: str, reset_url: str) -> bool:
    html = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; max-width: 560px; margin: 0 auto; padding: 40px 20px; color: #1f2937;">
      <div style="text-align: center; margin-bottom: 32px;">
        <h1 style="color: #f59e0b; font-size: 28px; margin: 0; font-weight: 800;">InfraQuip</h1>
      </div>
      <h2 style="color: #111827; font-size: 20px; font-weight: 700;">Reset Your Password</h2>
      <p style="color: #4b5563; line-height: 1.6; font-size: 15px;">
        We received a request to reset the password for your InfraQuip account. Click the button below to set a new password:
      </p>
      <div style="text-align: center; margin: 32px 0;">
        <a href="{html_lib.escape(reset_url)}"
           style="display: inline-block; background: #f59e0b; color: #111827; padding: 14px 32px; border-radius: 8px; text-decoration: none; font-weight: 700; font-size: 15px;">
          Reset Password
        </a>
      </div>
      <p style="color: #6b7280; font-size: 13px; line-height: 1.5;">
        If you did not request a password reset, you can safely ignore this email. Your password will remain unchanged.
      </p>
      {_get_email_footer()}
    </div>
    """
    return _send(email, "Reset your InfraQuip password", html)


def send_password_changed_email(email: str, full_name: str | None = None) -> bool:
    """Sent whenever a user changes or resets their InfraQuip account password."""
    base_url = _get_base_url()
    forgot_url = f"{base_url}/forgot-password"
    login_url = f"{base_url}/login"
    greeting = f"Hi {html_lib.escape(full_name)}," if full_name else "Hello,"
    info_email = html_lib.escape(getattr(settings, "INFO_EMAIL", "") or "info@infraquip.in")
    html = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; max-width: 560px; margin: 0 auto; padding: 40px 20px; color: #1f2937;">
      <div style="text-align: center; margin-bottom: 32px;">
        <h1 style="color: #f59e0b; font-size: 28px; margin: 0; font-weight: 800;">InfraQuip</h1>
        <p style="color: #6b7280; margin: 4px 0 0; font-size: 14px;">Construction Equipment Marketplace</p>
      </div>
      <h2 style="color: #111827; font-size: 20px; font-weight: 700;">🔒 Your Password Was Changed</h2>
      <p style="color: #4b5563; line-height: 1.6; font-size: 15px;">
        {greeting} this is a confirmation that the password for your InfraQuip account (<strong>{html_lib.escape(email)}</strong>) was recently updated.
      </p>
      <div style="margin: 24px 0; padding: 16px; background: #fef2f2; border-left: 4px solid #ef4444; border-radius: 6px;">
        <p style="margin: 0 0 4px; color: #991b1b; font-size: 14px; font-weight: 700;">
          Didn&apos;t make this change?
        </p>
        <p style="margin: 0; color: #7f1d1d; font-size: 13px; line-height: 1.5;">
          If you did not change your password, please <a href="{html_lib.escape(forgot_url)}" style="color: #991b1b; font-weight: 600;">reset your password immediately</a> and contact our team at <a href="mailto:{info_email}" style="color: #991b1b; font-weight: 600;">{info_email}</a>.
        </p>
      </div>
      <div style="text-align: center; margin: 28px 0;">
        <a href="{html_lib.escape(login_url)}"
           style="display: inline-block; background: #f59e0b; color: #111827; padding: 12px 28px; border-radius: 8px; text-decoration: none; font-weight: 700; font-size: 15px;">
          Log In to InfraQuip →
        </a>
      </div>
      {_get_email_footer()}
    </div>
    """
    return _send(email, "Your InfraQuip password has been changed", html)


def send_account_request_received_email(email: str, full_name: str) -> bool:
    """Confirmation email sent immediately after user submits access request."""
    safe_name = html_lib.escape(full_name or "Applicant")
    html = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; max-width: 560px; margin: 0 auto; padding: 40px 20px; color: #1f2937;">
      <div style="text-align: center; margin-bottom: 32px;">
        <h1 style="color: #f59e0b; font-size: 28px; margin: 0; font-weight: 800;">InfraQuip</h1>
        <p style="color: #6b7280; margin: 4px 0 0; font-size: 14px;">Construction Equipment Marketplace</p>
      </div>
      <h2 style="color: #111827; font-size: 20px; font-weight: 700;">We've received your request, {safe_name}!</h2>
      <p style="color: #4b5563; line-height: 1.6; font-size: 15px;">
        Thank you for your interest in joining InfraQuip. Our admin team will review your business details and send your account credentials within <strong>24 hours</strong>.
      </p>
      <div style="margin: 24px 0; padding: 20px; background: #fef3c7; border-radius: 12px; border: 1px solid #fde68a;">
        <p style="margin: 0; color: #92400e; font-size: 14px; line-height: 1.5;">
          ⏳ <strong>What happens next?</strong><br/>
          Once approved, you will receive an email containing your temporary login credentials. You will be prompted to set your personal password upon your first login.
        </p>
      </div>
      {_get_email_footer()}
    </div>
    """
    return _send(email, "We received your InfraQuip access request", html)


def send_admin_account_request_alert_email(
    applicant_name: str,
    applicant_email: str,
    applicant_phone: str | None,
    role: str,
    company_name: str | None = None,
    city: str | None = None,
    gstin_pan: str | None = None,
) -> bool:
    """Alert sent to info@infraquip.in when a user submits an account creation request."""
    admin_inbox = getattr(settings, "INFO_EMAIL", "") or "info@infraquip.in"
    base_url = _get_base_url()
    review_url = f"{base_url}/admin/requests"
    role_label = html_lib.escape({"vendor": "Vendor", "broker": "Broker"}.get(role, "Customer"))
    html = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; max-width: 560px; margin: 0 auto; padding: 40px 20px; color: #1f2937;">
      <div style="text-align: center; margin-bottom: 24px;">
        <h1 style="color: #f59e0b; font-size: 28px; margin: 0; font-weight: 800;">InfraQuip</h1>
      </div>
      <h2 style="color: #111827; font-size: 20px; font-weight: 700;">New Account Application ({role_label})</h2>
      <p style="color: #4b5563; line-height: 1.6; font-size: 14px;">
        A new access request has been submitted and is waiting for admin review:
      </p>
      <div style="background: #f9fafb; border-radius: 12px; padding: 18px; border: 1px solid #e5e7eb; margin: 18px 0; font-size: 14px; line-height: 1.7;">
        <div><strong>Applicant:</strong> {html_lib.escape(applicant_name)}</div>
        <div><strong>Email:</strong> {html_lib.escape(applicant_email)}</div>
        <div><strong>Phone:</strong> {html_lib.escape(applicant_phone or 'Not provided')}</div>
        <div><strong>Role:</strong> {role_label}</div>
        <div><strong>Company:</strong> {html_lib.escape(company_name or 'N/A')}</div>
        <div><strong>City:</strong> {html_lib.escape(city or 'N/A')}</div>
        <div><strong>GSTIN / PAN:</strong> {html_lib.escape(gstin_pan or 'Not provided')}</div>
      </div>
      <div style="text-align: center; margin: 28px 0;">
        <a href="{html_lib.escape(review_url)}"
           style="display: inline-block; background: #f59e0b; color: #111827; padding: 12px 28px; border-radius: 8px; text-decoration: none; font-weight: 700; font-size: 15px;">
          Review Application in Admin
        </a>
      </div>
      {_get_email_footer()}
    </div>
    """
    return _send(
        admin_inbox,
        f"New Account Application [{role_label}]: {applicant_name}",
        html,
        reply_to=applicant_email,
    )


def send_account_approved_email(
    email: str, full_name: str, role: str, temp_password: str
) -> bool:
    """Sent when admin approves a request — includes temporary credentials."""
    role_label = {"vendor": "Vendor", "broker": "Broker"}.get(role, "Customer")
    base_url = _get_base_url()
    login_url = f"{base_url}/login"
    safe_name = html_lib.escape(full_name or "Partner")
    safe_email = html_lib.escape(email)
    safe_pwd = html_lib.escape(temp_password)
    
    html = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; max-width: 560px; margin: 0 auto; padding: 40px 20px; color: #1f2937;">
      <div style="text-align: center; margin-bottom: 32px;">
        <h1 style="color: #f59e0b; font-size: 28px; margin: 0; font-weight: 800;">InfraQuip</h1>
      </div>
      <h2 style="color: #111827; font-size: 20px; font-weight: 700;">🎉 Your {role_label} Account is Approved!</h2>
      <p style="color: #4b5563; line-height: 1.6; font-size: 15px;">
        Hi {safe_name}, your InfraQuip account request has been verified and approved. Here are your temporary login details:
      </p>
      <div style="margin: 24px 0; padding: 24px; background: #111827; border-radius: 12px; font-family: monospace;">
        <p style="margin: 0 0 6px; color: #9ca3af; font-size: 12px; text-transform: uppercase;">Login Email</p>
        <p style="margin: 0 0 16px; color: #f9fafb; font-size: 16px; font-weight: 600;">{safe_email}</p>
        <p style="margin: 0 0 6px; color: #9ca3af; font-size: 12px; text-transform: uppercase;">Temporary Password</p>
        <p style="margin: 0; color: #f59e0b; font-size: 20px; font-weight: 700; letter-spacing: 0.08em;">{safe_pwd}</p>
      </div>
      <div style="margin: 20px 0; padding: 16px; background: #fef2f2; border-left: 4px solid #ef4444; border-radius: 6px;">
        <p style="margin: 0 0 4px; color: #991b1b; font-size: 14px; font-weight: 700;">
          ⏱️ Valid for 24 hours only
        </p>
        <p style="margin: 0; color: #7f1d1d; font-size: 13px; line-height: 1.5;">
          This temporary password will expire in 24 hours. Please log in immediately and set your personal password.
        </p>
      </div>
      <div style="text-align: center; margin: 28px 0;">
        <a href="{html_lib.escape(login_url)}"
           style="display: inline-block; background: #f59e0b; color: #111827; padding: 14px 32px; border-radius: 8px; text-decoration: none; font-weight: 700; font-size: 15px;">
          Log In to InfraQuip →
        </a>
      </div>
      {_get_email_footer()}
    </div>
    """
    return _send(email, "Your InfraQuip account is ready — temporary credentials inside", html)


def send_account_rejected_email(email: str, full_name: str, reason: str) -> bool:
    safe_name = html_lib.escape(full_name or "Applicant")
    safe_reason = html_lib.escape(reason or "No specific reason provided.")
    info_email = html_lib.escape(getattr(settings, "INFO_EMAIL", "") or "info@infraquip.in")
    html = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; max-width: 560px; margin: 0 auto; padding: 40px 20px; color: #1f2937;">
      <div style="text-align: center; margin-bottom: 32px;">
        <h1 style="color: #f59e0b; font-size: 28px; margin: 0; font-weight: 800;">InfraQuip</h1>
      </div>
      <h2 style="color: #111827; font-size: 20px; font-weight: 700;">Update on Your Account Request</h2>
      <p style="color: #4b5563; line-height: 1.6; font-size: 15px;">
        Hi {safe_name}, thank you for your interest in InfraQuip. We were unable to approve your account application at this time.
      </p>
      <div style="margin: 20px 0; padding: 16px; background: #fef2f2; border-left: 4px solid #ef4444; border-radius: 4px;">
        <p style="margin: 0; color: #991b1b; font-size: 14px;"><strong>Reason:</strong> {safe_reason}</p>
      </div>
      <p style="color: #6b7280; font-size: 14px; line-height: 1.5;">
        If you have additional documentation or questions, please feel free to reach out to our team at <a href="mailto:{info_email}" style="color: #d97706;">{info_email}</a>.
      </p>
      {_get_email_footer()}
    </div>
    """
    return _send(email, "Update on your InfraQuip account request", html)


def send_listing_created_email(email: str, vendor_name: str, machine_title: str, dashboard_url: str) -> bool:
    """Sent to vendor when a listing is submitted for admin review."""
    safe_name = html_lib.escape(vendor_name or "Partner")
    safe_title = html_lib.escape(machine_title or "Equipment Listing")
    html = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; max-width: 560px; margin: 0 auto; padding: 40px 20px; color: #1f2937;">
      <div style="text-align: center; margin-bottom: 32px;">
        <h1 style="color: #f59e0b; font-size: 28px; margin: 0; font-weight: 800;">InfraQuip</h1>
      </div>
      <h2 style="color: #111827; font-size: 20px; font-weight: 700;">Listing Submitted for Review 🚜</h2>
      <p style="color: #4b5563; line-height: 1.6; font-size: 15px;">
        Hi {safe_name}, your machine listing <strong>"{safe_title}"</strong> has been successfully submitted and is under review by our quality team.
      </p>
      <p style="color: #4b5563; line-height: 1.6; font-size: 15px;">
        Listings are typically verified within <strong>24 hours</strong>. You'll receive another notification as soon as it goes live.
      </p>
      <div style="text-align: center; margin: 28px 0;">
        <a href="{html_lib.escape(dashboard_url)}"
           style="display: inline-block; background: #f59e0b; color: #111827; padding: 12px 28px; border-radius: 8px; text-decoration: none; font-weight: 700; font-size: 15px;">
          View in Dashboard
        </a>
      </div>
      {_get_email_footer()}
    </div>
    """
    return _send(email, f"Listing Submitted: {machine_title}", html)


def send_listing_approved_email(
    email: str, vendor_name: str, machine_title: str, listing_url: str = ""
) -> bool:
    if not listing_url:
        listing_url = f"{_get_base_url()}/machines"
    safe_name = html_lib.escape(vendor_name or "Partner")
    safe_title = html_lib.escape(machine_title or "Equipment Listing")
    html = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; max-width: 560px; margin: 0 auto; padding: 40px 20px; color: #1f2937;">
      <div style="text-align: center; margin-bottom: 32px;">
        <h1 style="color: #f59e0b; font-size: 28px; margin: 0; font-weight: 800;">InfraQuip</h1>
      </div>
      <h2 style="color: #111827; font-size: 20px; font-weight: 700;">✅ Your Listing is Live!</h2>
      <p style="color: #4b5563; line-height: 1.6; font-size: 15px;">
        Hi {safe_name}, your equipment listing <strong>"{safe_title}"</strong> has been approved and is now live on the marketplace.
      </p>
      <div style="text-align: center; margin: 28px 0;">
        <a href="{html_lib.escape(listing_url)}"
           style="display: inline-block; background: #f59e0b; color: #111827; padding: 12px 28px; border-radius: 8px; text-decoration: none; font-weight: 700; font-size: 15px;">
          View Public Listing
        </a>
      </div>
      {_get_email_footer()}
    </div>
    """
    return _send(email, f"Listing Approved: {machine_title}", html)


def send_listing_rejected_email(
    email: str, vendor_name: str, machine_title: str, reason: str
) -> bool:
    base_url = _get_base_url()
    dashboard_url = f"{base_url}/dashboard/vendor/listings"
    safe_name = html_lib.escape(vendor_name or "Partner")
    safe_title = html_lib.escape(machine_title or "Equipment Listing")
    safe_reason = html_lib.escape(reason or "Updates requested by admin team.")
    html = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; max-width: 560px; margin: 0 auto; padding: 40px 20px; color: #1f2937;">
      <div style="text-align: center; margin-bottom: 32px;">
        <h1 style="color: #f59e0b; font-size: 28px; margin: 0; font-weight: 800;">InfraQuip</h1>
      </div>
      <h2 style="color: #111827; font-size: 20px; font-weight: 700;">Action Required on Your Listing</h2>
      <p style="color: #4b5563; line-height: 1.6; font-size: 15px;">
        Hi {safe_name}, your listing <strong>"{safe_title}"</strong> requires updates before it can be published:
      </p>
      <div style="margin: 20px 0; padding: 16px; background: #fef2f2; border-left: 4px solid #ef4444; border-radius: 4px;">
        <p style="margin: 0; color: #991b1b; font-size: 14px;"><strong>Reason:</strong> {safe_reason}</p>
      </div>
      <div style="text-align: center; margin: 28px 0;">
        <a href="{html_lib.escape(dashboard_url)}"
           style="display: inline-block; background: #f59e0b; color: #111827; padding: 12px 28px; border-radius: 8px; text-decoration: none; font-weight: 700; font-size: 15px;">
          Edit Listing in Dashboard
        </a>
      </div>
      {_get_email_footer()}
    </div>
    """
    return _send(email, f"Action Required: {machine_title}", html)


def send_enquiry_received_email(
    vendor_email: str, vendor_name: str,
    customer_name: str, machine_title: str,
    dashboard_url: str,
    enquiry_number: Optional[str] = None,
) -> bool:
    import html as html_lib
    if not is_deliverable_email(vendor_email):
        logger.warning(f"Skipping enquiry email to non-deliverable address: {vendor_email}")
        return False
    safe_vendor = html_lib.escape(vendor_name or "Vendor Partner")
    safe_customer = html_lib.escape(customer_name or "A customer")
    safe_title = html_lib.escape(machine_title or "Equipment Enquiry")
    safe_enq = html_lib.escape(enquiry_number) if enquiry_number else None
    enq_ref_html = (
        f'<p style="color: #6b7280; font-size: 13px; margin: 4px 0 16px;">Enquiry Reference: <strong style="color: #111827;">{safe_enq}</strong></p>'
        if safe_enq
        else ""
    )
    subject = f"New Enquiry [{enquiry_number}]: {machine_title}" if enquiry_number else f"New Enquiry: {machine_title}"
    html = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; max-width: 560px; margin: 0 auto; padding: 40px 20px; color: #1f2937;">
      <div style="text-align: center; margin-bottom: 32px;">
        <h1 style="color: #f59e0b; font-size: 28px; margin: 0; font-weight: 800;">InfraQuip</h1>
      </div>
      <h2 style="color: #111827; font-size: 20px; font-weight: 700;">📬 New Customer Enquiry Received!</h2>
      <p style="color: #4b5563; line-height: 1.6; font-size: 15px;">
        Hi {safe_vendor}, <strong>{safe_customer}</strong> just submitted an enquiry for <strong>"{safe_title}"</strong>.
      </p>
      {enq_ref_html}
      <div style="text-align: center; margin: 28px 0;">
        <a href="{html_lib.escape(dashboard_url)}"
           style="display: inline-block; background: #f59e0b; color: #111827; padding: 12px 28px; border-radius: 8px; text-decoration: none; font-weight: 700; font-size: 15px;">
          View &amp; Reply to Enquiry
        </a>
      </div>
      {_get_email_footer()}
    </div>
    """
    return _send(vendor_email, subject, html)


def send_enquiry_customer_confirmation_email(
    customer_email: str,
    customer_name: str,
    machine_title: str,
    dashboard_url: str,
    enquiry_number: Optional[str] = None,
) -> bool:
    import html as html_lib
    if not is_deliverable_email(customer_email):
        logger.warning(f"Skipping customer enquiry confirmation to non-deliverable address: {customer_email}")
        return False
    safe_name = html_lib.escape(customer_name or "Customer")
    safe_title = html_lib.escape(machine_title or "Equipment Enquiry")
    safe_enq = html_lib.escape(enquiry_number) if enquiry_number else None
    enq_ref_html = (
        f'<p style="color: #6b7280; font-size: 13px; margin: 4px 0 16px;">Enquiry Reference: <strong style="color: #111827;">{safe_enq}</strong></p>'
        if safe_enq
        else ""
    )
    subject = f"Enquiry Submitted [{enquiry_number}]: {machine_title}" if enquiry_number else f"Enquiry Submitted: {machine_title}"
    html = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; max-width: 560px; margin: 0 auto; padding: 40px 20px; color: #1f2937;">
      <div style="text-align: center; margin-bottom: 32px;">
        <h1 style="color: #f59e0b; font-size: 28px; margin: 0; font-weight: 800;">InfraQuip</h1>
      </div>
      <h2 style="color: #111827; font-size: 20px; font-weight: 700;">✅ We've Sent Your Enquiry!</h2>
      <p style="color: #4b5563; line-height: 1.6; font-size: 15px;">
        Hi {safe_name}, your enquiry for <strong>"{safe_title}"</strong> has been received and forwarded to the equipment partner. You can expect a response within 24 hours.
      </p>
      {enq_ref_html}
      <div style="text-align: center; margin: 28px 0;">
        <a href="{html_lib.escape(dashboard_url)}"
           style="display: inline-block; background: #f59e0b; color: #111827; padding: 12px 28px; border-radius: 8px; text-decoration: none; font-weight: 700; font-size: 15px;">
          Track Your Enquiry
        </a>
      </div>
      {_get_email_footer()}
    </div>
    """
    return _send(customer_email, subject, html)


def send_admin_enquiry_followup_email(
    recipient_email: str,
    recipient_name: str,
    subject: str,
    message: str,
    machine_title: str,
    thread_url: str,
    enquiry_number: Optional[str] = None,
) -> tuple[bool, Optional[str]]:
    import html as html_lib
    effective_provider_var.set(None)
    if not is_deliverable_email(recipient_email):
        return False, None
    safe_name = html_lib.escape(recipient_name or "Partner")
    safe_title = html_lib.escape(machine_title or "Equipment Enquiry")
    safe_msg = html_lib.escape(message).replace("\n", "<br/>")
    safe_enq = html_lib.escape(enquiry_number) if enquiry_number else None
    enq_ref_html = (
        f'<p style="color: #6b7280; font-size: 13px; margin: 4px 0 16px;">Enquiry Reference: <strong style="color: #111827;">{safe_enq}</strong></p>'
        if safe_enq
        else ""
    )
    html = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; max-width: 560px; margin: 0 auto; padding: 40px 20px; color: #1f2937;">
      <div style="text-align: center; margin-bottom: 32px;">
        <h1 style="color: #f59e0b; font-size: 28px; margin: 0; font-weight: 800;">InfraQuip</h1>
      </div>
      <h2 style="color: #111827; font-size: 20px; font-weight: 700;">Update Regarding "{safe_title}"</h2>
      {enq_ref_html}
      <p style="color: #4b5563; line-height: 1.6; font-size: 15px;">Hi {safe_name},</p>
      <div style="background: #f9fafb; border-left: 4px solid #f59e0b; padding: 14px 16px; border-radius: 6px; margin: 16px 0; color: #374151; font-size: 14px; line-height: 1.6;">
        {safe_msg}
      </div>
      <div style="text-align: center; margin: 28px 0;">
        <a href="{html_lib.escape(thread_url)}"
           style="display: inline-block; background: #f59e0b; color: #111827; padding: 12px 28px; border-radius: 8px; text-decoration: none; font-weight: 700; font-size: 15px;">
          Open Enquiry in Dashboard
        </a>
      </div>
      {_get_email_footer()}
    </div>
    """
    ok = _send(recipient_email, subject, html)
    return ok, effective_provider_var.get()


def send_enquiry_reply_email(
    recipient_email: str,
    recipient_name: str,
    sender_name: str,
    machine_title: str,
    message_preview: str,
    dashboard_url: str,
    enquiry_number: Optional[str] = None,
) -> None:
    import html as html_lib
    safe_recipient = html_lib.escape(recipient_name or "Customer")
    safe_sender = html_lib.escape(sender_name or "Vendor")
    safe_title = html_lib.escape(machine_title or "Equipment")
    safe_preview = html_lib.escape((message_preview or "")[:300])
    safe_enq = html_lib.escape(enquiry_number) if enquiry_number else None
    enq_ref_html = (
        f'<p style="color: #6b7280; font-size: 13px; margin: 4px 0 16px;">Enquiry Reference: <strong style="color: #111827;">{safe_enq}</strong></p>'
        if safe_enq
        else ""
    )
    subject = f"New Response [{enquiry_number}]: {machine_title}" if enquiry_number else f"New Response: {machine_title}"
    body = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; max-width: 560px; margin: 0 auto; padding: 40px 20px; color: #1f2937;">
      <div style="text-align: center; margin-bottom: 32px;">
        <h1 style="color: #f59e0b; font-size: 28px; margin: 0; font-weight: 800;">InfraQuip</h1>
      </div>
      <h2 style="color: #111827; font-size: 20px; font-weight: 700;">💬 New Reply on Your Enquiry</h2>
      <p style="color: #4b5563; line-height: 1.6; font-size: 15px;">
        Hi {safe_recipient}, <strong>{safe_sender}</strong> has responded regarding <strong>"{safe_title}"</strong>.
      </p>
      {enq_ref_html}
      <div style="background: #f9fafb; border-left: 4px solid #f59e0b; padding: 12px 16px; border-radius: 6px; margin: 16px 0; color: #374151; font-size: 14px;">
        "{safe_preview}"
      </div>
      <div style="text-align: center; margin: 28px 0;">
        <a href="{html_lib.escape(dashboard_url)}"
           style="display: inline-block; background: #f59e0b; color: #111827; padding: 12px 28px; border-radius: 8px; text-decoration: none; font-weight: 700; font-size: 15px;">
          View Thread &amp; Respond
        </a>
      </div>
      {_get_email_footer()}
    </div>
    """
    _send(recipient_email, subject, body)


def send_ownership_docs_requested_email(
    vendor_email: str,
    vendor_name: str,
    machine_title: str,
    identifier: str,
    note: Optional[str],
    dashboard_url: str,
) -> None:
    import html as html_lib
    safe_name = html_lib.escape(vendor_name or "Partner")
    safe_title = html_lib.escape(machine_title or "Equipment Listing")
    safe_ident = html_lib.escape(identifier or "N/A")
    safe_note = html_lib.escape(note or "Please upload official ownership proof (RC Book, Purchase Invoice, or written owner authorization) in your Vendor Dashboard.")
    body = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; max-width: 560px; margin: 0 auto; padding: 40px 20px; color: #1f2937;">
      <div style="text-align: center; margin-bottom: 32px;">
        <h1 style="color: #f59e0b; font-size: 28px; margin: 0; font-weight: 800;">InfraQuip</h1>
      </div>
      <h2 style="color: #b45309; font-size: 20px; font-weight: 700;">⚠️ Ownership Verification Required</h2>
      <p style="color: #4b5563; line-height: 1.6; font-size: 15px;">
        Hi {safe_name}, our compliance team noticed a duplicate equipment listing matching identifier <strong>{safe_ident}</strong> for <strong>"{safe_title}"</strong>.
      </p>
      <div style="background: #fffbeb; border: 1px solid #fcd34d; padding: 14px 16px; border-radius: 8px; margin: 16px 0; color: #92400e; font-size: 14px;">
        <strong>Admin Request:</strong> {safe_note}
      </div>
      <p style="color: #4b5563; line-height: 1.6; font-size: 14px;">
        To keep listings exclusive to true equipment owners or explicitly authorized brokers, please upload your ownership document / written consent so our team can approve your listing.
      </p>
      <div style="text-align: center; margin: 28px 0;">
        <a href="{html_lib.escape(dashboard_url)}"
           style="display: inline-block; background: #f59e0b; color: #111827; padding: 12px 28px; border-radius: 8px; text-decoration: none; font-weight: 700; font-size: 15px;">
          Upload Ownership Documents
        </a>
      </div>
      {_get_email_footer()}
    </div>
    """
    _send(vendor_email, f"Action Required: Ownership Proof for {machine_title}", body)


def send_payment_receipt_email(
    email: str, name: str, plan_name: str, amount: float, period_end: str
) -> bool:
    safe_name = html_lib.escape(name or "Partner")
    safe_plan = html_lib.escape(plan_name or "Subscription")
    safe_period = html_lib.escape(period_end or "N/A")
    html = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; max-width: 560px; margin: 0 auto; padding: 40px 20px; color: #1f2937;">
      <div style="text-align: center; margin-bottom: 32px;">
        <h1 style="color: #f59e0b; font-size: 28px; margin: 0; font-weight: 800;">InfraQuip</h1>
      </div>
      <h2 style="color: #111827; font-size: 20px; font-weight: 700;">Payment Receipt 🎉</h2>
      <p style="color: #4b5563; font-size: 15px;">Hi {safe_name}, your subscription payment has been confirmed.</p>
      <div style="background: #f9fafb; border-radius: 12px; padding: 20px; margin: 20px 0; border: 1px solid #e5e7eb;">
        <table style="width: 100%; border-collapse: collapse; font-size: 14px;">
          <tr><td style="padding: 8px 0; color: #6b7280;">Plan</td><td style="text-align: right; font-weight: 600;">{safe_plan}</td></tr>
          <tr><td style="padding: 8px 0; color: #6b7280;">Amount Paid</td><td style="text-align: right; font-weight: 600;">₹{amount:,.0f}</td></tr>
          <tr><td style="padding: 8px 0; color: #6b7280;">Next Billing Date</td><td style="text-align: right; font-weight: 600;">{safe_period}</td></tr>
        </table>
      </div>
      {_get_email_footer()}
    </div>
    """
    return _send(email, f"Receipt: InfraQuip {plan_name}", html)


def send_account_reactivation_otp_email(
    email: str, otp: str, full_name: str | None = None
) -> bool:
    """Sent when a blocked user requests an OTP to verify identity for account reactivation."""
    greeting = f"Hi {html_lib.escape(full_name)}," if full_name else "Hello,"
    safe_otp = html_lib.escape(otp)
    html = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; max-width: 560px; margin: 0 auto; padding: 40px 20px; color: #1f2937;">
      <div style="text-align: center; margin-bottom: 32px;">
        <h1 style="color: #f59e0b; font-size: 28px; margin: 0; font-weight: 800;">InfraQuip</h1>
        <p style="color: #6b7280; margin: 4px 0 0; font-size: 14px;">Construction Equipment Marketplace</p>
      </div>
      <h2 style="color: #111827; font-size: 20px; font-weight: 700;">Account Reactivation Verification Code</h2>
      <p style="color: #4b5563; line-height: 1.6; font-size: 15px;">
        {greeting} we received a request to reactivate your blocked InfraQuip account. To confirm your identity and send your request to our administrators, use the one-time verification code below:
      </p>
      <div style="margin: 28px 0; padding: 24px; background: #111827; border-radius: 14px; text-align: center;">
        <p style="margin: 0 0 8px; color: #9ca3af; font-size: 12px; text-transform: uppercase; letter-spacing: 0.08em;">Reactivation Code</p>
        <p style="margin: 0; color: #f59e0b; font-size: 36px; font-weight: 800; letter-spacing: 0.25em; font-family: monospace;">{safe_otp}</p>
      </div>
      <div style="margin: 20px 0; padding: 14px 16px; background: #fef3c7; border-left: 4px solid #f59e0b; border-radius: 4px;">
        <p style="margin: 0; color: #92400e; font-size: 13px;">
          ⏱️ This OTP code is valid for <strong>10 minutes</strong>. Do not share this code with anyone.
        </p>
      </div>
      <p style="color: #6b7280; font-size: 13px; line-height: 1.5;">
        If you did not initiate this request, someone may have entered your email address. You can safely ignore this email.
      </p>
      {_get_email_footer()}
    </div>
    """
    return _send(email, f"Your InfraQuip Reactivation Code: {otp}", html)


def send_account_reactivated_email(
    email: str, full_name: str, temp_password: str
) -> bool:
    """Sent when admin approves reactivation and issues new temporary credentials."""
    base_url = _get_base_url()
    login_url = f"{base_url}/login"
    safe_name = html_lib.escape(full_name or "Partner")
    safe_email = html_lib.escape(email)
    safe_pwd = html_lib.escape(temp_password)
    
    html = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; max-width: 560px; margin: 0 auto; padding: 40px 20px; color: #1f2937;">
      <div style="text-align: center; margin-bottom: 32px;">
        <h1 style="color: #f59e0b; font-size: 28px; margin: 0; font-weight: 800;">InfraQuip</h1>
      </div>
      <h2 style="color: #111827; font-size: 20px; font-weight: 700;">🔓 Your Account Has Been Reactivated!</h2>
      <p style="color: #4b5563; line-height: 1.6; font-size: 15px;">
        Hi {safe_name}, your account reactivation request has been approved by the admin. Your failed login attempts counter has been reset, and a new temporary password has been generated for you:
      </p>
      <div style="margin: 24px 0; padding: 24px; background: #111827; border-radius: 12px; font-family: monospace;">
        <p style="margin: 0 0 6px; color: #9ca3af; font-size: 12px; text-transform: uppercase;">Login Email</p>
        <p style="margin: 0 0 16px; color: #f9fafb; font-size: 16px; font-weight: 600;">{safe_email}</p>
        <p style="margin: 0 0 6px; color: #9ca3af; font-size: 12px; text-transform: uppercase;">New Temporary Password</p>
        <p style="margin: 0; color: #f59e0b; font-size: 20px; font-weight: 700; letter-spacing: 0.08em;">{safe_pwd}</p>
      </div>
      <div style="margin: 20px 0; padding: 16px; background: #fef2f2; border-left: 4px solid #ef4444; border-radius: 6px;">
        <p style="margin: 0 0 4px; color: #991b1b; font-size: 14px; font-weight: 700;">
          ⏱️ Valid for 24 hours only
        </p>
        <p style="margin: 0; color: #7f1d1d; font-size: 13px; line-height: 1.5;">
          This temporary password will expire in 24 hours. Please log in promptly and set your new permanent password.
        </p>
      </div>
      <div style="text-align: center; margin: 28px 0;">
        <a href="{html_lib.escape(login_url)}"
           style="display: inline-block; background: #f59e0b; color: #111827; padding: 14px 32px; border-radius: 8px; text-decoration: none; font-weight: 700; font-size: 15px;">
          Log In to InfraQuip →
        </a>
      </div>
      {_get_email_footer()}
    </div>
    """
    return _send(email, "Your InfraQuip account is reactivated — new temporary password inside", html)


def send_temporary_password_reissued_email(
    email: str, full_name: str, temp_password: str
) -> bool:
    """Sent when a new 24-hour temporary password is requested by user or reissued by admin."""
    base_url = _get_base_url()
    login_url = f"{base_url}/login"
    safe_name = html_lib.escape(full_name or "Partner")
    safe_email = html_lib.escape(email)
    safe_pwd = html_lib.escape(temp_password)
    
    html = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; max-width: 560px; margin: 0 auto; padding: 40px 20px; color: #1f2937;">
      <div style="text-align: center; margin-bottom: 32px;">
        <h1 style="color: #f59e0b; font-size: 28px; margin: 0; font-weight: 800;">InfraQuip</h1>
      </div>
      <h2 style="color: #111827; font-size: 20px; font-weight: 700;">🔑 New Temporary Password Issued</h2>
      <p style="color: #4b5563; line-height: 1.6; font-size: 15px;">
        Hi {safe_name}, a new temporary password has been generated for your InfraQuip account. Your previous temporary password had expired or was requested anew:
      </p>
      <div style="margin: 24px 0; padding: 24px; background: #111827; border-radius: 12px; font-family: monospace;">
        <p style="margin: 0 0 6px; color: #9ca3af; font-size: 12px; text-transform: uppercase;">Login Email</p>
        <p style="margin: 0 0 16px; color: #f9fafb; font-size: 16px; font-weight: 600;">{safe_email}</p>
        <p style="margin: 0 0 6px; color: #9ca3af; font-size: 12px; text-transform: uppercase;">New Temporary Password</p>
        <p style="margin: 0; color: #f59e0b; font-size: 20px; font-weight: 700; letter-spacing: 0.08em;">{safe_pwd}</p>
      </div>
      <div style="margin: 20px 0; padding: 16px; background: #fffbeb; border-left: 4px solid #f59e0b; border-radius: 6px;">
        <p style="margin: 0 0 4px; color: #92400e; font-size: 14px; font-weight: 700;">
          ⏱️ Valid for 24 hours only
        </p>
        <p style="margin: 0; color: #b45309; font-size: 13px; line-height: 1.5;">
          This temporary password will expire in 24 hours. Please log in promptly and set your new permanent password.
        </p>
      </div>
      <div style="text-align: center; margin: 28px 0;">
        <a href="{html_lib.escape(login_url)}"
           style="display: inline-block; background: #f59e0b; color: #111827; padding: 14px 32px; border-radius: 8px; text-decoration: none; font-weight: 700; font-size: 15px;">
          Log In to InfraQuip →
        </a>
      </div>
      {_get_email_footer()}
    </div>
    """
    return _send(email, "Your New InfraQuip Temporary Password", html)



def _extract_provider_from_dispatch(dispatch_result: Any) -> str | None:
    """Extracts the provider strictly from an explicit provider value or dispatch metadata, never from recipient text."""
    if not dispatch_result:
        return None
    if isinstance(dispatch_result, (list, tuple)):
        for item in dispatch_result:
            extracted = _extract_provider_from_dispatch(item)
            if extracted:
                return extracted
        return None
    if isinstance(dispatch_result, dict):
        prov = dispatch_result.get("provider")
        if isinstance(prov, str) and prov.strip():
            return prov.strip().lower()
    if hasattr(dispatch_result, "provider"):
        prov = getattr(dispatch_result, "provider")
        if isinstance(prov, str) and prov.strip():
            return prov.strip().lower()
    if isinstance(dispatch_result, str):
        val = dispatch_result.strip().lower()
        if val in ("resend", "brevo", "smtp", "console"):
            return val
        match = re.search(r"\bvia\s+(resend|brevo|smtp|console)\b", val)
        if match:
            return match.group(1)
        if "logged to console" in val:
            return "console"
    return None


def get_from_email_for_provider(provider: str | None = None, dispatch_result: Any = None) -> str:
    """Returns the sender email address configured for the selected provider."""
    explicit_provider = (provider or "").strip().lower()
    if explicit_provider and explicit_provider != "auto":
        chosen = explicit_provider
    else:
        # Determine provider strictly from dispatch metadata or request-local state, never recipient text
        extracted = _extract_provider_from_dispatch(dispatch_result) or effective_provider_var.get()
        if extracted and extracted != "auto":
            chosen = extracted
        else:
            chosen = (provider or settings.EMAIL_PROVIDER).lower()

    if chosen == "resend":
        return settings.RESEND_FROM_EMAIL or "noreply@mail.infraquip.in"
    if chosen == "brevo":
        return getattr(settings, "BREVO_FROM_EMAIL", "") or settings.SMTP_FROM_EMAIL or "noreply@mail.infraquip.in"
    if chosen == "smtp":
        return settings.SMTP_FROM_EMAIL or settings.SMTP_USER or "noreply@mail.infraquip.in"
    if chosen == "auto":
        if settings.RESEND_API_KEY:
            return settings.RESEND_FROM_EMAIL or "noreply@mail.infraquip.in"
        if getattr(settings, "BREVO_API_KEY", ""):
            return getattr(settings, "BREVO_FROM_EMAIL", "") or settings.SMTP_FROM_EMAIL or "noreply@mail.infraquip.in"
        if settings.SMTP_HOST and settings.SMTP_USER:
            return settings.SMTP_FROM_EMAIL or settings.SMTP_USER or "noreply@mail.infraquip.in"
    return "noreply@mail.infraquip.in"


def send_test_email(to: str, provider: str | None = None) -> tuple[bool, str]:
    """Diagnostic function to test email delivery and return descriptive status."""
    effective_provider_var.set(None)
    chosen_provider = (provider or settings.EMAIL_PROVIDER).lower()
    subject = "InfraQuip Email Service Diagnostic Test"
    base_url = _get_base_url()
    html = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; max-width: 560px; margin: 0 auto; padding: 32px 20px; color: #1f2937;">
      <h2 style="color: #f59e0b; margin-top: 0;">InfraQuip Diagnostic Test Email</h2>
      <p>This is a live test email sent from InfraQuip to verify delivery.</p>
      <div style="background: #f3f4f6; padding: 16px; border-radius: 8px; font-family: monospace; font-size: 13px;">
        <p style="margin: 0 0 6px;"><strong>Recipient:</strong> {to}</p>
        <p style="margin: 0 0 6px;"><strong>Tested Provider:</strong> {chosen_provider}</p>
        <p style="margin: 0;"><strong>Base URL:</strong> {base_url}</p>
      </div>
      {_get_email_footer()}
    </div>
    """

    if chosen_provider == "console":
        _send(to, subject, html, provider="console")
        effective_provider_var.set("console")
        return True, f"Email logged to console for {to}"

    if chosen_provider == "resend":
        if not settings.RESEND_API_KEY:
            return False, "RESEND_API_KEY is not configured."
        ok = _send_resend(to, subject, html)
        if ok:
            effective_provider_var.set("resend")
            return True, f"Email sent successfully via Resend to {to}"
        return False, "Resend send failed. Check server logs for details."

    if chosen_provider == "brevo":
        if not getattr(settings, "BREVO_API_KEY", ""):
            return False, "BREVO_API_KEY is not configured."
        ok = _send_brevo(to, subject, html)
        if ok:
            effective_provider_var.set("brevo")
            return True, f"Email sent successfully via Brevo to {to}"
        return False, "Brevo send failed. Check server logs for details."

    if chosen_provider == "smtp":
        if not settings.SMTP_HOST or not settings.SMTP_USER:
            return False, "SMTP_HOST or SMTP_USER is not configured."
        ok = _send_smtp(to, subject, html)
        if ok:
            effective_provider_var.set("smtp")
            return True, f"Email sent successfully via SMTP to {to}"
        return False, "SMTP send failed. Note: Render free tier blocks outbound SMTP ports 25, 465, 587. Use Resend or Brevo."

    # Auto dispatch or fallback using chosen_provider
    ok = _send(to, subject, html, provider=chosen_provider)
    if ok:
        provider_name = effective_provider_var.get() or chosen_provider
        return True, f"Email sent successfully via {provider_name.capitalize()} to {to}"
    return False, "Email dispatch failed. Neither Resend, Brevo, nor SMTP succeeded. Ensure API credentials are set on Render."


def send_account_already_exists_email(email: str, full_name: str) -> bool:
    """Sent when an applicant requests an account using an email already registered in InfraQuip."""
    base_url = _get_base_url()
    login_url = f"{base_url}/login"
    forgot_url = f"{base_url}/forgot-password"
    safe_name = html_lib.escape(full_name or "Applicant")
    safe_email = html_lib.escape(email)

    html = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; max-width: 560px; margin: 0 auto; padding: 40px 20px; color: #1f2937;">
      <div style="text-align: center; margin-bottom: 32px;">
        <h1 style="color: #f59e0b; font-size: 28px; margin: 0; font-weight: 800;">InfraQuip</h1>
        <p style="color: #6b7280; margin: 4px 0 0; font-size: 14px;">Construction Equipment Marketplace</p>
      </div>
      <h2 style="color: #111827; font-size: 20px; font-weight: 700;">Account Already Registered</h2>
      <p style="color: #4b5563; line-height: 1.6; font-size: 15px;">
        Hi {safe_name}, we received a request to create an account for <strong>{safe_email}</strong>, but an account with this email address is already active on InfraQuip.
      </p>
      <div style="margin: 28px 0; padding: 20px; background: #fef3c7; border-radius: 12px; border: 1px solid #fde68a;">
        <p style="margin: 0; color: #92400e; font-size: 14px; line-height: 1.5;">
          🔑 If you already have an account, you can log in directly or reset your password if you forgot your credentials.
        </p>
      </div>
      <div style="text-align: center; margin: 32px 0;">
        <a href="{html_lib.escape(login_url)}"
           style="display: inline-block; background: #f59e0b; color: #111827; padding: 12px 28px; border-radius: 8px; text-decoration: none; font-weight: 700; font-size: 15px; margin-right: 12px;">
          Log In
        </a>
        <a href="{html_lib.escape(forgot_url)}"
           style="display: inline-block; background: #111827; color: #f9fafb; padding: 12px 28px; border-radius: 8px; text-decoration: none; font-weight: 700; font-size: 15px;">
          Reset Password
        </a>
      </div>
      {_get_email_footer()}
    </div>
    """
    return _send(email, "Your InfraQuip account already exists", html)


def send_account_request_pending_reminder_email(email: str, full_name: str) -> bool:
    """Sent when an applicant resubmits while their previous account request is still pending review."""
    safe_name = html_lib.escape(full_name or "Applicant")
    safe_email = html_lib.escape(email)
    html = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; max-width: 560px; margin: 0 auto; padding: 40px 20px; color: #1f2937;">
      <div style="text-align: center; margin-bottom: 32px;">
        <h1 style="color: #f59e0b; font-size: 28px; margin: 0; font-weight: 800;">InfraQuip</h1>
        <p style="color: #6b7280; margin: 4px 0 0; font-size: 14px;">Construction Equipment Marketplace</p>
      </div>
      <h2 style="color: #111827; font-size: 20px; font-weight: 700;">Your Request is Already Under Review</h2>
      <p style="color: #4b5563; line-height: 1.6; font-size: 15px;">
        Hi {safe_name}, we already have an active access request on file for <strong>{safe_email}</strong>.
      </p>
      <div style="margin: 28px 0; padding: 20px; background: #fef3c7; border-radius: 12px; border: 1px solid #fde68a;">
        <p style="margin: 0; color: #92400e; font-size: 14px; line-height: 1.5;">
          ⏳ Our admin team reviews all business submissions within 24 hours. Once verified, you will receive an approval email with your login credentials.
        </p>
      </div>
      {_get_email_footer()}
    </div>
    """
    return _send(email, "Your InfraQuip access request is pending review", html)


def send_contact_inquiry_admin_email(
    target_inbox: str,
    sender_name: str,
    sender_email: str,
    sender_phone: str | None,
    topic: str,
    subject_line: str,
    message_text: str,
) -> tuple[bool, Optional[str]]:
    """Send an informational / contact inquiry email to info@infraquip.in or marketing@infraquip.in."""
    effective_provider_var.set(None)
    if not is_deliverable_email(target_inbox):
        return False, None
    safe_name = html_lib.escape(sender_name or "Website Visitor")
    safe_email = html_lib.escape(sender_email)
    safe_phone = html_lib.escape(sender_phone or "Not provided")
    safe_topic = html_lib.escape(topic.title())
    safe_subject = html_lib.escape(subject_line)
    safe_msg = html_lib.escape(message_text).replace("\n", "<br/>")
    html = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; max-width: 560px; margin: 0 auto; padding: 40px 20px; color: #1f2937;">
      <div style="text-align: center; margin-bottom: 24px;">
        <h1 style="color: #f59e0b; font-size: 28px; margin: 0; font-weight: 800;">InfraQuip</h1>
        <p style="color: #6b7280; margin: 4px 0 0; font-size: 13px;">Website Contact &amp; Information Desk</p>
      </div>
      <h2 style="color: #111827; font-size: 19px; font-weight: 700;">New Inquiry: {safe_subject}</h2>
      <div style="background: #f9fafb; border-radius: 12px; padding: 16px; border: 1px solid #e5e7eb; margin: 16px 0; font-size: 14px; line-height: 1.7;">
        <div><strong>Topic:</strong> {safe_topic}</div>
        <div><strong>From:</strong> {safe_name} (&lt;{safe_email}&gt;)</div>
        <div><strong>Phone:</strong> {safe_phone}</div>
      </div>
      <div style="background: #fffbeb; border-left: 4px solid #f59e0b; padding: 14px 16px; border-radius: 6px; margin: 16px 0; color: #374151; font-size: 14px; line-height: 1.6;">
        {safe_msg}
      </div>
      <p style="color: #6b7280; font-size: 12px;">Reply directly to this email to respond to {safe_name} ({safe_email}).</p>
      {_get_email_footer()}
    </div>
    """
    ok = _send(
        target_inbox,
        f"[InfraQuip {topic.title()}] {subject_line}",
        html,
        reply_to=sender_email,
    )
    return ok, effective_provider_var.get()


def send_contact_inquiry_confirmation_email(
    sender_email: str,
    sender_name: str,
    topic: str,
    subject_line: str,
    routed_inbox: str,
) -> bool:
    """Automated confirmation email sent to visitors who submit the Contact / Information form."""
    safe_name = html_lib.escape(sender_name or "Partner")
    safe_subject = html_lib.escape(subject_line)
    safe_topic = html_lib.escape(topic.title())
    safe_inbox = html_lib.escape(routed_inbox)
    html = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; max-width: 560px; margin: 0 auto; padding: 40px 20px; color: #1f2937;">
      <div style="text-align: center; margin-bottom: 24px;">
        <h1 style="color: #f59e0b; font-size: 28px; margin: 0; font-weight: 800;">InfraQuip</h1>
      </div>
      <h2 style="color: #111827; font-size: 20px; font-weight: 700;">We Received Your Message, {safe_name}!</h2>
      <p style="color: #4b5563; line-height: 1.6; font-size: 15px;">
        Thank you for reaching out to InfraQuip. Your <strong>{safe_topic}</strong> inquiry regarding <strong>"{safe_subject}"</strong> has been routed to our team at <a href="mailto:{safe_inbox}" style="color: #d97706;">{safe_inbox}</a>.
      </p>
      <div style="margin: 20px 0; padding: 16px; background: #fef3c7; border-radius: 10px; border: 1px solid #fde68a; color: #92400e; font-size: 14px;">
        ⏱️ We typically respond within 2 to 4 business hours (Mon–Sat, 9 AM – 7 PM IST).
      </div>
      {_get_email_footer()}
    </div>
    """
    return _send(
        sender_email,
        f"We received your message: {subject_line}",
        html,
        reply_to=routed_inbox,
    )
