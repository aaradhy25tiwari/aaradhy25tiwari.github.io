"use client";

import { useState, useEffect } from "react";
import { useSearchParams } from "next/navigation";
import Link from "next/link";
import { useForm, type FieldErrors } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { z } from "zod";
import {
  HardHat, Building2, Handshake, CheckCircle, CheckCircle2, Loader2, User,
  Phone, MapPin, FileText, MessageSquare, Hash, Info, AlertCircle
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { cn, scrollToTop } from "@/lib/utils";
import apiClient from "@/lib/api/client";
import { validateOptionalGstinOrPan, normalizeTaxId } from "@/lib/validation/gstin";

const normalizePhoneInput = (val?: string | null) =>
  String(val || "").replace(/[\s\-()]+/g, "").trim();

const PHONE_REGEX = /^\+?[1-9]\d{9,14}$/;

// ── Schema ────────────────────────────────────────────────────
const schema = z.object({
  full_name: z
    .string()
    .trim()
    .min(2, "Full name required")
    .max(150, "Full name is too long")
    .regex(/^[a-zA-Z\s.'-]+$/, "Full name may only contain letters, spaces, periods, hyphens, and apostrophes"),
  email: z.string().trim().email("Enter a valid email"),
  phone: z
    .string()
    .transform((v) => normalizePhoneInput(v))
    .refine((v) => PHONE_REGEX.test(v), {
      message: "Enter a valid 10–15 digit phone number (e.g. +91 98765 43210)",
    }),
  company_name: z.string().trim().min(2, "Company / firm name required"),
  city: z.string().trim().min(2, "City is required"),
  gstin_pan: z
    .string()
    .optional()
    .superRefine((val, ctx) => {
      const check = validateOptionalGstinOrPan(val);
      if (!check.valid) {
        ctx.addIssue({
          code: z.ZodIssueCode.custom,
          message: check.error || "Invalid GSTIN / PAN format.",
        });
      }
    }),
  message: z.string().trim().min(10, "Please describe your requirement (min 10 chars)"),
  agree_terms: z.boolean().refine((val) => val === true, {
    message: "You must agree to the Terms of Service and Privacy Policy",
  }),
});

type FormData = z.infer<typeof schema>;
type Role = "vendor" | "customer" | "broker";

const FIELD_ORDER: (keyof FormData)[] = [
  "full_name",
  "email",
  "phone",
  "city",
  "company_name",
  "gstin_pan",
  "message",
  "agree_terms",
];

const FIELD_LABELS: Record<keyof FormData, string> = {
  full_name: "Full Name",
  email: "Work Email",
  phone: "Phone",
  city: "City",
  company_name: "Company / Firm Name",
  gstin_pan: "GSTIN / PAN",
  message: "Fleet / Requirement Details",
  agree_terms: "Terms & Privacy Agreement",
};

// ── Field wrapper ─────────────────────────────────────────────
function Field({
  label, name, error, children, hint,
}: {
  label: string; name?: keyof FormData; error?: string; children: React.ReactNode; hint?: string;
}) {
  return (
    <div className="space-y-1.5" data-field={name}>
      <label className={cn("text-sm font-medium", error ? "text-destructive" : "text-foreground")}>
        {label}
      </label>
      {children}
      {hint && !error && <p className="text-xs text-muted-foreground">{hint}</p>}
      {error && (
        <p role="alert" className="text-xs font-medium text-destructive flex items-center gap-1">
          <AlertCircle className="h-3.5 w-3.5 shrink-0" />
          <span>{error}</span>
        </p>
      )}
    </div>
  );
}

const inputCls = (err?: string) =>
  cn(
    "w-full rounded-xl border bg-background px-4 py-3 text-sm outline-none transition-all focus:ring-2",
    err
      ? "border-destructive ring-2 ring-destructive/25 bg-destructive/5 focus:ring-destructive/30 focus:border-destructive"
      : "border-border focus:ring-primary/20 focus:border-primary"
  );

// ── Component ─────────────────────────────────────────────────
export function AccountRequestForm() {
  const searchParams = useSearchParams();
  const paramRole = (searchParams.get("role") as Role) || "vendor";
  const [role, setRole] = useState<Role>(paramRole);
  const [submitted, setSubmitted] = useState(false);
  const [serverError, setServerError] = useState<{
    message: string;
    field: keyof FormData | null;
  } | null>(null);
  const [companyPrompt, setCompanyPrompt] = useState<string | null>(null);
  const [checkingCompany, setCheckingCompany] = useState(false);

  const {
    register,
    handleSubmit,
    watch,
    setValue,
    setError,
    setFocus,
    formState: { errors, isSubmitting },
  } = useForm<FormData>({
    resolver: zodResolver(schema),
  });

  const focusAndScrollToField = (fieldName: keyof FormData) => {
    if (typeof document !== "undefined") {
      const wrapper =
        document.querySelector<HTMLElement>(`[data-field="${fieldName}"]`) ??
        document.querySelector<HTMLElement>(`[name="${fieldName}"]`);
      wrapper?.scrollIntoView({ behavior: "smooth", block: "center" });
    }
    try {
      setFocus(fieldName);
    } catch {
      /* ignore focus errors on custom fields */
    }
  };

  useEffect(() => {
    const subscription = watch((_values, { name }) => {
      if (name && serverError?.field === name) {
        setServerError(null);
      }
    });
    return () => subscription.unsubscribe();
  }, [watch, serverError?.field]);

  const onInvalid = (fieldErrors: FieldErrors<FormData>) => {
    const firstField = FIELD_ORDER.find((f) => Boolean(fieldErrors[f]));
    if (!firstField) return;
    const msg = fieldErrors[firstField]?.message || "Please check this field.";
    setServerError({
      message: `Please fix ${FIELD_LABELS[firstField]}: ${msg}`,
      field: firstField,
    });
    focusAndScrollToField(firstField);
  };

  const watchedTaxId = watch("gstin_pan");
  useEffect(() => {
    const cleaned = normalizeTaxId(watchedTaxId);
    if (!cleaned || (cleaned.length !== 10 && cleaned.length !== 15)) {
      setCompanyPrompt(null);
      setCheckingCompany(false);
      return;
    }
    const validation = validateOptionalGstinOrPan(cleaned);
    if (!validation.valid) {
      setCompanyPrompt(null);
      setCheckingCompany(false);
      return;
    }

    let cancelled = false;
    const timer = setTimeout(async () => {
      setCheckingCompany(true);
      try {
        const { data } = await apiClient.get<{ valid: boolean; exists: boolean; message: string | null }>(
          `/account-requests/check-company?gstin_pan=${encodeURIComponent(cleaned)}`
        );
        if (!cancelled) {
          setCompanyPrompt(data.exists ? (data.message || "Users are already registered from this company; you will be added as an additional user") : null);
        }
      } catch {
        if (!cancelled) setCompanyPrompt(null);
      } finally {
        if (!cancelled) setCheckingCompany(false);
      }
    }, 350);

    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [watchedTaxId]);

  const onSubmit = async (data: FormData) => {
    setServerError(null);
    const normalizedTax = normalizeTaxId(data.gstin_pan);
    const normalizedPhone = normalizePhoneInput(data.phone);
    try {
      await apiClient.post("/account-requests", {
        ...data,
        phone: normalizedPhone,
        gstin_pan: normalizedTax || undefined,
        role,
      });
      setSubmitted(true);
      scrollToTop();
    } catch (err: unknown) {
      const anyErr = err as {
        response?: { data?: { detail?: unknown } };
        message?: string;
      };
      const detail = anyErr?.response?.data?.detail;
      if (Array.isArray(detail) && detail.length > 0) {
        let firstField: keyof FormData | null = null;
        let firstMessage = "";

        for (const item of detail) {
          if (!item || typeof item !== "object") continue;
          const loc = Array.isArray((item as { loc?: unknown }).loc)
            ? ((item as { loc: unknown[] }).loc)
            : [];
          const rawField = loc[loc.length - 1];
          const rawMsg =
            typeof (item as { msg?: unknown }).msg === "string"
              ? (item as { msg: string }).msg.replace(/^Value error,\s*/i, "").trim()
              : "Invalid value.";
          if (typeof rawField === "string" && rawField in FIELD_LABELS) {
            const fieldKey = rawField as keyof FormData;
            setError(fieldKey, { type: "server", message: rawMsg });
            if (!firstField) {
              firstField = fieldKey;
              firstMessage = rawMsg;
            }
          } else if (!firstMessage) {
            firstMessage = rawMsg;
          }
        }

        if (firstField) {
          setServerError({
            message: `Please fix ${FIELD_LABELS[firstField]}: ${firstMessage}`,
            field: firstField,
          });
          focusAndScrollToField(firstField);
          return;
        }
      }

      setServerError({
        message: err instanceof Error ? err.message : "Something went wrong. Please try again.",
        field: null,
      });
    }
  };

  // ── Success state ─────────────────────────────────────────
  if (submitted) {
    return (
      <div className="card-surface p-8 text-center space-y-5">
        <div className="flex justify-center">
          <div className="flex h-20 w-20 items-center justify-center rounded-full bg-emerald-500/10">
            <CheckCircle className="h-10 w-10 text-emerald-400" />
          </div>
        </div>
        <div>
          <h2 className="font-bold text-xl mb-2">Request Submitted!</h2>
          <p className="text-muted-foreground text-sm leading-relaxed">
            We've received your access request and will review it within{" "}
            <span className="font-semibold text-foreground">24 hours</span>.
          </p>
        </div>
        <div className="rounded-xl border border-amber-500/20 bg-amber-500/5 p-4 text-sm text-amber-600 dark:text-amber-400 text-left">
          <p className="font-semibold mb-1">📧 Check your email</p>
          <p>
            Once approved, you'll receive an email with your{" "}
            <span className="font-semibold">temporary login credentials</span>. You'll
            be asked to set a new password on your first login.
          </p>
        </div>
        <p className="text-xs text-muted-foreground">
          Questions? Contact us at{" "}
          <a href="mailto:info@infraquip.in" className="text-primary hover:underline">
            info@infraquip.in
          </a>
        </p>
      </div>
    );
  }

  return (
    <div className="card-surface p-6 sm:p-8">
      {/* Role selector */}
      <div className="mb-10">
        <p className="mb-6 text-sm font-semibold text-foreground text-center">
          What kind of account do you want to create?
        </p>
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
          {(["vendor", "customer", "broker"] as Role[]).map((r) => {
            const active = role === r;
            return (
              <button
                key={r}
                type="button"
                aria-pressed={active}
                onClick={() => setRole(r)}
                className={cn(
                  "relative flex flex-col items-center rounded-2xl p-5 text-center transition-all min-h-[16rem]",
                  active
                    ? "border-2 border-emerald-500 bg-emerald-500/5 text-emerald-500"
                    : "border border-border/50 bg-card text-muted-foreground hover:border-emerald-500/40 hover:bg-muted/40"
                )}
              >
                {/* Checkmark for active state */}
                {active && (
                  <span className="absolute top-0 right-0 flex h-7 w-7 items-center justify-center rounded-bl-xl rounded-tr-[14px] bg-emerald-600 text-white">
                    <CheckCircle2 className="h-4 w-4" />
                  </span>
                )}
                {!active && (
                  <span className="absolute top-0 right-0 flex h-7 w-7 items-center justify-center rounded-bl-xl rounded-tr-[14px] bg-border/40 text-muted-foreground/30">
                    <CheckCircle2 className="h-4 w-4" />
                  </span>
                )}

                {/* Top Title */}
                <span className={cn("text-base font-bold mb-auto mt-2", active ? "text-emerald-500" : "text-foreground")}>
                  {r === "vendor" ? "Vendor" : r === "broker" ? "Broker" : "Customer"}
                </span>

                {/* Center Icon */}
                <div
                  className={cn(
                    "my-6 flex items-center justify-center transition-all",
                    active ? "text-emerald-500 scale-110" : "text-muted-foreground opacity-60 grayscale"
                  )}
                >
                  {r === "vendor" ? (
                    <HardHat className="h-16 w-16" strokeWidth={1.5} />
                  ) : r === "broker" ? (
                    <Handshake className="h-16 w-16" strokeWidth={1.5} />
                  ) : (
                    <Building2 className="h-16 w-16" strokeWidth={1.5} />
                  )}
                </div>

                {/* Bottom Description */}
                <span className="text-xs leading-relaxed opacity-80 mt-auto px-1">
                  {r === "vendor"
                    ? "Post an equipment as a vendor"
                    : r === "broker"
                    ? "Source machinery and match lease leads for infrastructure projects."
                    : "Look for equipments as a customer"}
                </span>
              </button>
            );
          })}
        </div>
      </div>

      <form onSubmit={handleSubmit(onSubmit, onInvalid)} className="space-y-4" noValidate>
        {/* Full name */}
        <Field label="Full Name" name="full_name" error={errors.full_name?.message}>
          <div className="relative">
            <User className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-muted-foreground" />
            <input
              type="text"
              autoComplete="name"
              placeholder="Rajesh Sharma"
              aria-invalid={Boolean(errors.full_name)}
              suppressHydrationWarning
              {...register("full_name")}
              className={cn(inputCls(errors.full_name?.message), "pl-10")}
            />
          </div>
        </Field>

        {/* Email */}
        <Field label="Work Email" name="email" error={errors.email?.message}>
          <input
            type="email"
            autoComplete="email"
            placeholder="you@company.com"
            aria-invalid={Boolean(errors.email)}
            suppressHydrationWarning
            {...register("email")}
            className={inputCls(errors.email?.message)}
          />
        </Field>

        {/* Phone + City row */}
        <div className="grid grid-cols-2 gap-3">
          <Field label="Phone" name="phone" error={errors.phone?.message}>
            <div className="relative">
              <Phone className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-muted-foreground" />
              <input
                type="tel"
                autoComplete="tel"
                placeholder="+91 98765 43210"
                aria-invalid={Boolean(errors.phone)}
                suppressHydrationWarning
                {...register("phone")}
                className={cn(inputCls(errors.phone?.message), "pl-10")}
              />
            </div>
          </Field>
          <Field label="City" name="city" error={errors.city?.message}>
            <div className="relative">
              <MapPin className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-muted-foreground" />
              <input
                type="text"
                placeholder="Pune"
                aria-invalid={Boolean(errors.city)}
                suppressHydrationWarning
                {...register("city")}
                className={cn(inputCls(errors.city?.message), "pl-10")}
              />
            </div>
          </Field>
        </div>

        {/* Company name */}
        <Field label="Company / Firm Name" name="company_name" error={errors.company_name?.message}>
          <div className="relative">
            <FileText className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-muted-foreground" />
            <input
              type="text"
              placeholder="Sharma Construction Pvt. Ltd."
              aria-invalid={Boolean(errors.company_name)}
              suppressHydrationWarning
              {...register("company_name")}
              className={cn(inputCls(errors.company_name?.message), "pl-10")}
            />
          </div>
        </Field>

        {/* GSTIN / PAN (optional) */}
        <Field
          label="GSTIN / PAN"
          name="gstin_pan"
          error={errors.gstin_pan?.message}
          hint="Optional — 15-character GSTIN (e.g. 27AAPFU0939F1ZV) or 10-character PAN"
        >
          <div className="relative">
            <Hash className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-muted-foreground" />
            <input
              type="text"
              maxLength={15}
              placeholder="27AAPFU0939F1ZV or AAPFU0939F"
              aria-invalid={Boolean(errors.gstin_pan)}
              suppressHydrationWarning
              {...register("gstin_pan", {
                onChange: (e) => {
                  const upper = String(e.target.value || "").replace(/\s+/g, "").toUpperCase();
                  setValue("gstin_pan", upper, { shouldValidate: upper.length === 15 || upper.length === 10 || upper.length === 0 });
                },
              })}
              className={cn(inputCls(errors.gstin_pan?.message), "pl-10 pr-9 font-mono uppercase")}
            />
            {checkingCompany && (
              <Loader2 className="absolute right-3 top-1/2 -translate-y-1/2 h-4 w-4 animate-spin text-muted-foreground" />
            )}
          </div>
          {companyPrompt && !errors.gstin_pan && (
            <div className="mt-2 flex items-start gap-2 rounded-xl border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-amber-700 dark:text-amber-300">
              <Info className="h-4 w-4 shrink-0 mt-0.5 text-amber-500" />
              <span>{companyPrompt}</span>
            </div>
          )}
        </Field>

        {/* Message */}
        <Field
          label={role === "vendor" ? "Tell us about your fleet" : role === "broker" ? "Tell us about your brokerage" : "What equipment do you need?"}
          name="message"
          error={errors.message?.message}
          hint="A brief description helps us approve your account faster"
        >
          <div className="relative">
            <MessageSquare className="absolute left-3 top-3.5 h-4 w-4 text-muted-foreground" />
            <textarea
              rows={3}
              aria-invalid={Boolean(errors.message)}
              placeholder={
                role === "vendor"
                  ? "e.g. I own 3 JCB excavators and 2 cranes available for rent in Pune region..."
                  : role === "broker"
                    ? "e.g. I broker excavators and cranes for highway projects across Maharashtra..."
                    : "e.g. Looking to rent excavators and loaders for a 6-month highway project in Maharashtra..."
              }
              {...register("message")}
              className={cn(
                "w-full rounded-xl border bg-background pl-10 pr-4 py-3 text-sm outline-none transition-all focus:ring-2 resize-none",
                errors.message
                  ? "border-destructive ring-2 ring-destructive/25 bg-destructive/5 focus:ring-destructive/30 focus:border-destructive"
                  : "border-border focus:ring-primary/20 focus:border-primary"
              )}
            />
          </div>
        </Field>

        {/* Consent Checkbox */}
        <div
          className={cn(
            "space-y-1 pt-1 rounded-xl p-2 transition-all",
            errors.agree_terms && "border border-destructive bg-destructive/5 ring-2 ring-destructive/20"
          )}
          data-field="agree_terms"
        >
          <label className="flex items-start gap-2.5 cursor-pointer select-none">
            <input
              type="checkbox"
              aria-invalid={Boolean(errors.agree_terms)}
              {...register("agree_terms")}
              className="mt-1 h-4 w-4 rounded border-border text-primary focus:ring-primary/20 accent-amber-500"
            />
            <span className="text-xs text-muted-foreground leading-relaxed">
              I agree to InfraQuip&apos;s{" "}
              <a href="/terms" target="_blank" className="text-primary hover:underline font-medium">
                Terms of Service
              </a>
              ,{" "}
              <a href="/privacy" target="_blank" className="text-primary hover:underline font-medium">
                Privacy Policy
              </a>
              , and{" "}
              <a href="/cookies" target="_blank" className="text-primary hover:underline font-medium">
                Cookie Policy
              </a>
              .
            </span>
          </label>
          {errors.agree_terms && (
            <p className="text-xs text-destructive pl-6.5">{errors.agree_terms.message}</p>
          )}
        </div>

        {/* Server error */}
        {serverError && (
          <div className="rounded-xl bg-destructive/10 border border-destructive/20 px-4 py-3 text-sm text-destructive">
            {serverError.message}
          </div>
        )}

        <Button
          type="submit"
          className="w-full btn-amber-glow"
          size="lg"
          disabled={isSubmitting}
        >
          {isSubmitting ? (
            <><Loader2 className="h-4 w-4 animate-spin" />Submitting request…</>
          ) : (
            `Request ${role === "vendor" ? "Vendor" : role === "broker" ? "Broker" : "Customer"} Account`
          )}
        </Button>

        <p className="text-center text-xs text-muted-foreground pt-1">
          Already have an account?{" "}
          <Link
            href={role === "vendor" ? "/login?role=vendor" : "/login"}
            className="text-primary hover:underline font-medium"
          >
            Log in
          </Link>
        </p>
      </form>
    </div>
  );
}
