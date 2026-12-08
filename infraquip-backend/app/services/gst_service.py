"""
GSTIN & PAN Validation + GST Portal Verification Abstraction Service.

Provides:
1. Strict 15-character Indian GSTIN format & Luhn mod-36 checksum validation.
2. 10-character Indian PAN format validation and GSTIN/PAN normalization.
3. Async `fetch_gst_details(gstin)` abstraction layer triggered by Admin on demand,
   supporting free/sandbox testing (default when no paid key is configured) as well
   as third-party GSP wrappers (gstinapi.in, sandbox.co.in).
"""
import re
import logging
from typing import Optional
import httpx

from app.config import settings

logger = logging.getLogger(__name__)

ALPHABET_MOD36 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
GSTIN_REGEX = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1}$")
PAN_REGEX = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]{1}$")
VALID_GST_STATE_CODES = {f"{i:02d}" for i in range(1, 39)} | {"97", "99"}

SANDBOX_TEST_GSTINS = {
    "00AAAAA0000A1ZT": {
        "gstin": "00AAAAA0000A1ZT",
        "legal_name": "SANDBOX INFRAQUIP TEST ENTERPRISES PRIVATE LIMITED",
        "trade_name": "INFRAQUIP SANDBOX TEST",
        "status": "Active",
        "state": "Maharashtra",
        "taxpayer_type": "Regular",
        "registration_date": "2018-07-01",
        "address": "Plot 42, MIDC Industrial Estate, Pune, Maharashtra - 411014",
        "mode": "sandbox",
    }
}

STATE_CODE_MAP = {
    "01": "Jammu and Kashmir",
    "02": "Himachal Pradesh",
    "03": "Punjab",
    "04": "Chandigarh",
    "05": "Uttarakhand",
    "06": "Haryana",
    "07": "Delhi",
    "08": "Rajasthan",
    "09": "Uttar Pradesh",
    "10": "Bihar",
    "11": "Sikkim",
    "12": "Arunachal Pradesh",
    "13": "Nagaland",
    "14": "Manipur",
    "15": "Mizoram",
    "16": "Tripura",
    "17": "Meghalaya",
    "18": "Assam",
    "19": "West Bengal",
    "20": "Jharkhand",
    "21": "Odisha",
    "22": "Chhattisgarh",
    "23": "Madhya Pradesh",
    "24": "Gujarat",
    "25": "Daman and Diu",
    "26": "Dadra and Nagar Haveli and Daman and Diu",
    "27": "Maharashtra",
    "28": "Andhra Pradesh (Old)",
    "29": "Karnataka",
    "30": "Goa",
    "31": "Lakshadweep",
    "32": "Kerala",
    "33": "Tamil Nadu",
    "34": "Puducherry",
    "35": "Andaman and Nicobar Islands",
    "36": "Telangana",
    "37": "Andhra Pradesh",
    "38": "Ladakh",
    "97": "Other Territory",
    "99": "Centre Jurisdiction",
}


def compute_gstin_checksum(first14: str) -> str:
    """Compute the 15th checksum character using Indian GST Luhn mod-36."""
    total = 0
    for idx, ch in enumerate(first14):
        cp = ALPHABET_MOD36.index(ch)
        factor = 2 if idx % 2 == 1 else 1
        prod = cp * factor
        total += (prod // 36) + (prod % 36)
    return ALPHABET_MOD36[(36 - (total % 36)) % 36]


def normalize_identifier(value: Optional[str]) -> Optional[str]:
    """Strip whitespace and uppercase GSTIN/PAN."""
    if value is None:
        return None
    cleaned = re.sub(r"\s+", "", value).upper()
    return cleaned or None


def validate_gstin(value: str, *, allow_sandbox: bool = False) -> tuple[bool, Optional[str]]:
    """
    Validate a 15-character Indian GSTIN (format, state code, and Luhn mod-36 checksum).
    Returns (is_valid, error_message).
    """
    cleaned = normalize_identifier(value)
    if not cleaned:
        return False, "GSTIN is required."

    if allow_sandbox and cleaned in SANDBOX_TEST_GSTINS:
        return True, None

    if len(cleaned) != 15:
        return False, f"GSTIN must be strictly 15 alphanumeric characters (got {len(cleaned)})."

    if not GSTIN_REGEX.match(cleaned):
        return False, "Invalid GSTIN pattern. Expected 15-character format like 27AAPFU0939F1ZV."

    state_code = cleaned[:2]
    if state_code not in VALID_GST_STATE_CODES:
        return False, f"Invalid GST state code '{state_code}'."

    expected_check = compute_gstin_checksum(cleaned[:14])
    if cleaned[14] != expected_check:
        return False, "Invalid GSTIN checksum digit (15th character). Please check for typos."

    return True, None


def validate_pan(value: str) -> tuple[bool, Optional[str]]:
    """Validate a 10-character Indian PAN."""
    cleaned = normalize_identifier(value)
    if not cleaned:
        return False, "PAN is required."
    if len(cleaned) != 10 or not PAN_REGEX.match(cleaned):
        return False, "Invalid PAN format. Expected 10-character format like AAPFU0939F."
    return True, None


def extract_gstin_and_pan(gstin_pan: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """
    Validate and extract normalized (gstin, pan) from a `gstin_pan` input.
    Accepts None/empty, a valid 15-char GSTIN (from which PAN chars 3..12 are also derived),
    or a valid 10-char PAN. Raises ValueError on malformed/incomplete values.
    """
    cleaned = normalize_identifier(gstin_pan)
    if not cleaned:
        return None, None

    if len(cleaned) == 10:
        ok, err = validate_pan(cleaned)
        if not ok:
            raise ValueError(err or "Invalid PAN format.")
        return None, cleaned

    if len(cleaned) == 15:
        ok, err = validate_gstin(cleaned)
        if not ok:
            raise ValueError(err or "Invalid GSTIN format.")
        return cleaned, cleaned[2:12]

    raise ValueError(
        "GSTIN must be strictly 15 alphanumeric characters (e.g. 27AAPFU0939F1ZV) or PAN must be 10 characters (e.g. AAPFU0939F)."
    )


async def fetch_gst_details(gstin: str) -> dict:
    """
    Fetch taxpayer legal/trade name and status for a GSTIN.
    Called on-demand when an Admin clicks "Verify GST" to minimize API credits.
    Defaults to free Sandbox mode when paid GSP credentials are not configured.
    """
    cleaned = normalize_identifier(gstin) or ""
    ok, err = validate_gstin(cleaned, allow_sandbox=True)
    if not ok:
        raise ValueError(err or "Invalid GSTIN.")

    if cleaned in SANDBOX_TEST_GSTINS:
        return SANDBOX_TEST_GSTINS[cleaned]

    provider = (getattr(settings, "GSTIN_API_PROVIDER", "sandbox") or "sandbox").lower()
    api_key = getattr(settings, "GSTIN_API_KEY", "") or ""
    api_secret = getattr(settings, "GSTIN_API_SECRET", "") or ""
    custom_base = getattr(settings, "GSTIN_API_BASE_URL", "") or ""

    # ── Provider 1: GSTIN API (gstinapi.in) ──────────────────────
    if provider == "gstinapi" and api_key:
        base_url = custom_base.rstrip("/") if custom_base else "https://sheet.gstinapi.com/check"
        url = f"{base_url}/{api_key}/{cleaned}"
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(url)
            if resp.status_code == 200:
                payload = resp.json()
                data = payload.get("data") if isinstance(payload, dict) and isinstance(payload.get("data"), dict) else payload
                if isinstance(data, dict) and (data.get("lgnm") or data.get("legal_name")):
                    addr_obj = data.get("pradr", {}).get("addr", {}) if isinstance(data.get("pradr"), dict) else {}
                    addr_parts = [
                        addr_obj.get("bno"),
                        addr_obj.get("bnm"),
                        addr_obj.get("st"),
                        addr_obj.get("loc"),
                        addr_obj.get("dst"),
                        addr_obj.get("stcd"),
                        addr_obj.get("pncd"),
                    ]
                    address = data.get("address") or ", ".join(str(p) for p in addr_parts if p)
                    return {
                        "gstin": cleaned,
                        "legal_name": data.get("lgnm") or data.get("legal_name") or "",
                        "trade_name": data.get("tradeNam") or data.get("trade_name") or data.get("lgnm") or "",
                        "status": data.get("sts") or data.get("status") or "Unknown",
                        "state": STATE_CODE_MAP.get(cleaned[:2], ""),
                        "taxpayer_type": data.get("dty") or data.get("taxpayer_type") or "Regular",
                        "registration_date": data.get("rgdt") or data.get("registration_date"),
                        "address": address or None,
                        "mode": "live_gstinapi",
                    }
            logger.warning(f"gstinapi lookup returned status={resp.status_code} for {cleaned}")
        except Exception as exc:
            logger.warning(f"gstinapi request error for {cleaned}: {exc}")

    # ── Provider 2: Sandbox.co.in ────────────────────────────────
    if provider == "sandbox_co" and api_key and api_secret:
        base_url = custom_base.rstrip("/") if custom_base else "https://api.sandbox.co.in"
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                auth_resp = await client.post(
                    f"{base_url}/authenticate",
                    headers={"x-api-key": api_key, "x-api-secret": api_secret, "x-api-version": "1.0"},
                )
                if auth_resp.status_code == 200:
                    access_token = auth_resp.json().get("access_token")
                    if access_token:
                        gst_resp = await client.get(
                            f"{base_url}/gsp/public/gstin/{cleaned}",
                            headers={
                                "Authorization": access_token,
                                "x-api-key": api_key,
                                "x-api-version": "1.0",
                            },
                        )
                        if gst_resp.status_code == 200:
                            data = gst_resp.json().get("data") or {}
                            return {
                                "gstin": cleaned,
                                "legal_name": data.get("lgnm") or "",
                                "trade_name": data.get("tradeNam") or data.get("lgnm") or "",
                                "status": data.get("sts") or "Unknown",
                                "state": STATE_CODE_MAP.get(cleaned[:2], ""),
                                "taxpayer_type": data.get("dty") or "Regular",
                                "registration_date": data.get("rgdt"),
                                "address": (data.get("pradr") or {}).get("adr") if isinstance(data.get("pradr"), dict) else None,
                                "mode": "live_sandbox_co",
                            }
        except Exception as exc:
            logger.warning(f"sandbox.co.in request error for {cleaned}: {exc}")

    # ── Free-tier Sandbox Fallback (no paid GSP configured) ──────
    state_name = STATE_CODE_MAP.get(cleaned[:2], "Unknown State")
    pan_part = cleaned[2:12]
    entity_char = pan_part[3]
    entity_type = {
        "C": "Private/Public Limited Company",
        "P": "Proprietorship / Individual",
        "F": "Partnership Firm / LLP",
        "H": "Hindu Undivided Family (HUF)",
        "T": "Trust",
    }.get(entity_char, "Registered Business Entity")

    return {
        "gstin": cleaned,
        "legal_name": None,
        "trade_name": None,
        "status": "Format & Checksum Valid (Sandbox Provision)",
        "state": state_name,
        "pan": pan_part,
        "entity_type": entity_type,
        "taxpayer_type": "Sandbox Provision — Configure GSTIN_API_KEY for live portal fetch",
        "registration_date": None,
        "address": f"Jurisdiction: {state_name} (State Code {cleaned[:2]})",
        "mode": "sandbox",
        "note": (
            "GSTIN structure and Luhn mod-36 checksum verified offline. "
            "Set GSTIN_API_PROVIDER and GSTIN_API_KEY in backend .env to fetch live Legal/Trade Name from the GST portal "
            "(or test with sandbox GSTIN 00AAAAA0000A1ZT)."
        ),
    }
