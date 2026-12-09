"use client";

import { useState, useEffect } from "react";
import { useSearchParams } from "next/navigation";
import Link from "next/link";
import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { z } from "zod";
import {
  HardHat, Building2, Handshake, CheckCircle, CheckCircle2, Loader2, User,
  Phone, MapPin, FileText, MessageSquare, Hash, Info
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { cn, scrollToTop } from "@/lib/utils";
import apiClient from "@/lib/api/client";
import { validateOptionalGstinOrPan, normalizeTaxId } from "@/lib/validation/gstin";

// ── Schema ────────────────────────────────────────────────────
const schema = z.object({
  full_name: z.string().min(2, "Full name required"),
  email: z.string().email("Enter a valid email"),
  phone: z.string().min(10, "Enter a valid phone number"),
  company_name: z.string().min(2, "Company / firm name required"),
  city: z.string().min(2, "City is required"),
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
  message: z.string().min(10, "Please describe your requirement (min 10 chars)"),
  agree_terms: z.boolean().refine((val) => val === true, {
    message: "You must agree to the Terms of Service and Privacy Policy",
  }),
});

type FormData = z.infer<typeof schema>;
type Role = "vendor" | "customer" | "broker";

// ── Field wrapper ─────────────────────────────────────────────
function Field({
  label, error, children, hint,
}: {
  label: string; error?: string; children: React.ReactNode; hint?: string;
}) {
  return (
    <div className="space-y-1.5">
      <label className="text-sm font-medium text-foreground">{label}</label>
      {children}
      {hint && !error && <p className="text-xs text-muted-foreground">{hint}</p>}
      {error && <p className="text-xs text-destructive">{error}</p>}
    </div>
  );
}

const inputCls = (err?: string) =>
  cn(
    "w-full rounded-xl border bg-background px-4 py-3 text-sm outline-none transition-all focus:ring-2 focus:ring-primary/20 focus:border-primary",
    err ? "border-destructive" : "border-border"
  );

// ── Component ─────────────────────────────────────────────────
export function AccountRequestForm() {
  const searchParams = useSearchParams();
  const paramRole = (searchParams.get("role") as Role) || "vendor";
  const [role, setRole] = useState<Role>(paramRole);
  const isVendorContext = searchParams.get("role") === "vendor" || role === "vendor";
  const [submitted, setSubmitted] = useState(false);
  const [serverError, setServerError] = useState<string | null>(null);
  const [companyPrompt, setCompanyPrompt] = useState<string | null>(null);
  const [checkingCompany, setCheckingCompany] = useState(false);

  const { register, handleSubmit, watch, setValue, formState: { errors, isSubmitting } } = useForm<FormData>({
    resolver: zodResolver(schema),
  });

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
    try {
      await apiClient.post("/account-requests", {
        ...data,
        gstin_pan: normalizedTax || undefined,
        role,
      });
      setSubmitted(true);
      scrollToTop();
    } catch (err: unknown) {
      setServerError(
        err instanceof Error ? err.message : "Something went wrong. Please try again."
      );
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
          <a href="mailto:support@infraquip.in" className="text-primary hover:underline">
            support@infraquip.in
          </a>
        </p>
      </div>
    );
  }

  return (
    <div className="card-surface p-6 sm:p-8">
      {/* Vendor Portal Tab Switcher */}
      {isVendorContext && (
        <div className="mb-6 space-y-3">
          <div className="flex rounded-xl bg-muted p-1 border border-border">
            <Link
              href="/login?role=vendor"
              className="flex-1 py-2 text-center text-xs font-semibold rounded-lg text-muted-foreground hover:text-foreground transition-colors flex items-center justify-center gap-1.5"
            >
              <HardHat className="h-3.5 w-3.5 text-amber-500" />
              Vendor Log In
            </Link>
            <div className="flex-1 py-2 text-center text-xs font-bold rounded-lg bg-background text-foreground shadow-sm">
              Register as Vendor
            </div>
          </div>
          <div className="rounded-xl bg-amber-500/10 border border-amber-500/25 p-3 text-xs flex items-center justify-between gap-2 text-amber-600 dark:text-amber-400">
            <span>🚜 Apply for Vendor Access to list your machinery across India.</span>
            <Link href="/login?role=vendor" className="font-bold underline hover:text-foreground shrink-0">
              Already registered? Log in →
            </Link>
          </div>
        </div>
      )}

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

      <form onSubmit={handleSubmit(onSubmit)} className="space-y-4" noValidate>
        {/* Full name */}
        <Field label="Full Name" error={errors.full_name?.message}>
          <div className="relative">
            <User className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-muted-foreground" />
            <input
              type="text"
              autoComplete="name"
              placeholder="Rajesh Sharma"
              {...register("full_name")}
              className={cn(inputCls(errors.full_name?.message), "pl-10")}
            />
          </div>
        </Field>

        {/* Email */}
        <Field label="Work Email" error={errors.email?.message}>
          <input
            type="email"
            autoComplete="email"
            placeholder="you@company.com"
            {...register("email")}
            className={inputCls(errors.email?.message)}
          />
        </Field>

        {/* Phone + City row */}
        <div className="grid grid-cols-2 gap-3">
          <Field label="Phone" error={errors.phone?.message}>
            <div className="relative">
              <Phone className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-muted-foreground" />
              <input
                type="tel"
                autoComplete="tel"
                placeholder="+91 98765 43210"
                {...register("phone")}
                className={cn(inputCls(errors.phone?.message), "pl-10")}
              />
            </div>
          </Field>
          <Field label="City" error={errors.city?.message}>
            <div className="relative">
              <MapPin className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-muted-foreground" />
              <input
                type="text"
                placeholder="Pune"
                {...register("city")}
                className={cn(inputCls(errors.city?.message), "pl-10")}
              />
            </div>
          </Field>
        </div>

        {/* Company name */}
        <Field label="Company / Firm Name" error={errors.company_name?.message}>
          <div className="relative">
            <FileText className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-muted-foreground" />
            <input
              type="text"
              placeholder="Sharma Construction Pvt. Ltd."
              {...register("company_name")}
              className={cn(inputCls(errors.company_name?.message), "pl-10")}
            />
          </div>
        </Field>

        {/* GSTIN / PAN (optional) */}
        <Field
          label="GSTIN / PAN"
          error={errors.gstin_pan?.message}
          hint="Optional — 15-character GSTIN (e.g. 27AAPFU0939F1ZV) or 10-character PAN"
        >
          <div className="relative">
            <Hash className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-muted-foreground" />
            <input
              type="text"
              maxLength={15}
              placeholder="27AAPFU0939F1ZV or AAPFU0939F"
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
          error={errors.message?.message}
          hint="A brief description helps us approve your account faster"
        >
          <div className="relative">
            <MessageSquare className="absolute left-3 top-3.5 h-4 w-4 text-muted-foreground" />
            <textarea
              rows={3}
              placeholder={
                role === "vendor"
                  ? "e.g. I own 3 JCB excavators and 2 cranes available for rent in Pune region..."
                  : role === "broker"
                    ? "e.g. I broker excavators and cranes for highway projects across Maharashtra..."
                    : "e.g. Looking to rent excavators and loaders for a 6-month highway project in Maharashtra..."
              }
              {...register("message")}
              className={cn(
                "w-full rounded-xl border bg-background pl-10 pr-4 py-3 text-sm outline-none transition-all focus:ring-2 focus:ring-primary/20 focus:border-primary resize-none",
                errors.message ? "border-destructive" : "border-border"
              )}
            />
          </div>
        </Field>

        {/* Consent Checkbox */}
        <div className="space-y-1 pt-1">
          <label className="flex items-start gap-2.5 cursor-pointer select-none">
            <input
              type="checkbox"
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
            {serverError}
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
