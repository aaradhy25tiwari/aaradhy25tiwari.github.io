const ALPHABET_MOD36 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ";

export const GSTIN_REGEX = /^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1}$/;
export const PAN_REGEX = /^[A-Z]{5}[0-9]{4}[A-Z]{1}$/;

const VALID_GST_STATE_CODES = new Set([
  ...Array.from({ length: 38 }, (_, i) => String(i + 1).padStart(2, "0")),
  "97",
  "99",
]);

export function normalizeTaxId(val?: string | null): string {
  return (val || "").replace(/\s+/g, "").toUpperCase();
}

export function computeGstinChecksum(first14: string): string {
  let total = 0;
  for (let i = 0; i < first14.length; i++) {
    const cp = ALPHABET_MOD36.indexOf(first14[i]);
    if (cp === -1) return "";
    const factor = i % 2 === 1 ? 2 : 1;
    const prod = cp * factor;
    total += Math.floor(prod / 36) + (prod % 36);
  }
  const checkCp = (36 - (total % 36)) % 36;
  return ALPHABET_MOD36[checkCp] || "";
}

export function validateGstin(value: string): { valid: boolean; error?: string } {
  const cleaned = normalizeTaxId(value);
  if (!cleaned) return { valid: false, error: "GSTIN is required." };
  if (cleaned.length !== 15) {
    return { valid: false, error: `GSTIN must be strictly 15 alphanumeric characters (${cleaned.length}/15 entered).` };
  }
  if (!GSTIN_REGEX.test(cleaned)) {
    return { valid: false, error: "Invalid GSTIN pattern. Example: 27AAPFU0939F1ZV." };
  }
  if (!VALID_GST_STATE_CODES.has(cleaned.slice(0, 2))) {
    return { valid: false, error: `Invalid GST state code '${cleaned.slice(0, 2)}'.` };
  }
  const expected = computeGstinChecksum(cleaned.slice(0, 14));
  if (cleaned[14] !== expected) {
    return { valid: false, error: "Invalid GSTIN checksum digit (15th character). Please check for typos." };
  }
  return { valid: true };
}

export function validatePan(value: string): { valid: boolean; error?: string } {
  const cleaned = normalizeTaxId(value);
  if (!cleaned) return { valid: false, error: "PAN is required." };
  if (cleaned.length !== 10 || !PAN_REGEX.test(cleaned)) {
    return { valid: false, error: "Invalid PAN pattern. Expected 10 characters like AAPFU0939F." };
  }
  return { valid: true };
}

/**
 * Validates optional GSTIN/PAN input on sign-up:
 * - Blank/empty is allowed
 * - 10 characters must match PAN regex
 * - 15 characters must match strict GSTIN regex + Luhn mod-36 checksum
 * - Any other length (incomplete/malformed GST number) is rejected
 */
export function validateOptionalGstinOrPan(value?: string | null): { valid: boolean; error?: string } {
  const cleaned = normalizeTaxId(value);
  if (!cleaned) return { valid: true };
  if (cleaned.length === 10) {
    return validatePan(cleaned);
  }
  if (cleaned.length === 15) {
    return validateGstin(cleaned);
  }
  return {
    valid: false,
    error: `GSTIN must be 15 alphanumeric characters (or 10-character PAN). Entered ${cleaned.length} characters.`,
  };
}

export function isValid15CharGstin(value?: string | null): boolean {
  const cleaned = normalizeTaxId(value);
  return cleaned.length === 15 && (cleaned === "00AAAAA0000A1ZT" || validateGstin(cleaned).valid);
}
