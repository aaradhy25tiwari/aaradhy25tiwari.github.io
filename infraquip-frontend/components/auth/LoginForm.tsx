"use client";

import { useState, useMemo } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { z } from "zod";
import { Eye, EyeOff, Loader2, AlertTriangle, ShieldAlert, HardHat, Plus, Clock, KeyRound } from "lucide-react";
import { Button } from "@/components/ui/button";
import { getSupabaseClient } from "@/lib/supabase/client";
import { extractApiErrorMessage } from "@/lib/api/client";
import Link from "next/link";

const schema = z.object({
  emailOrPhone: z.string().min(3, "Enter a valid email or phone number"),
  password: z.string().min(6, "Password must be at least 6 characters"),
});

type FormData = z.infer<typeof schema>;

export function LoginForm() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const isVendorRole = searchParams.get("role") === "vendor";
  const rawRedirect = searchParams.get("redirect") || searchParams.get("redirectTo");
  // Prevent Open Redirect: must start with '/' and resolve strictly to the app origin
  const safeRedirect = useMemo(() => {
    if (!rawRedirect || !rawRedirect.startsWith("/") || rawRedirect.startsWith("//") || rawRedirect.startsWith("/\\")) {
      return null;
    }
    try {
      const baseOrigin = typeof window !== "undefined" && window.location.origin ? window.location.origin : "http://localhost";
      const resolved = new URL(rawRedirect, baseOrigin);
      if (resolved.origin === baseOrigin) {
        return `${resolved.pathname}${resolved.search}${resolved.hash}`;
      }
      return null;
    } catch {
      return null;
    }
  }, [rawRedirect]);

  const supabase = getSupabaseClient();
  const [showPassword, setShowPassword] = useState(false);
  const [serverError, setServerError] = useState<string | null>(null);
  const [isBlocked, setIsBlocked] = useState(false);
  const [attemptsRemaining, setAttemptsRemaining] = useState<number | null>(null);
  const [attemptedEmail, setAttemptedEmail] = useState("");
  const [isTempPasswordExpired, setIsTempPasswordExpired] = useState(false);
  const [isPermanentPassword, setIsPermanentPassword] = useState(false);
  const [isRequestingTempPwd, setIsRequestingTempPwd] = useState(false);
  const [tempPwdSentMsg, setTempPwdSentMsg] = useState<string | null>(null);

  const handleQuickRequestTempPwd = async () => {
    if (!attemptedEmail) return;
    setIsRequestingTempPwd(true);
    setServerError(null);
    setIsPermanentPassword(false);
    try {
      const apiClient = (await import("@/lib/api/client")).default;
      const { data } = await apiClient.post<{
        success: boolean;
        message: string;
        eligible?: boolean;
        requires_otp?: boolean;
      }>("/auth/request-temporary-password", {
        email: attemptedEmail,
      });

      if (data.eligible === false) {
        setIsPermanentPassword(true);
        setServerError(data.message);
        setTempPwdSentMsg(null);
        return;
      }

      setTempPwdSentMsg(data.message || "A verification code has been sent to your email.");
    } catch (err: any) {
      setServerError(extractApiErrorMessage(err, "Failed to request new temporary password."));
    } finally {
      setIsRequestingTempPwd(false);
    }
  };

  const {
    register,
    handleSubmit,
    formState: { errors, isSubmitting },
  } = useForm<FormData>({ resolver: zodResolver(schema) });

  const onSubmit = async (data: FormData) => {
    setServerError(null);
    setIsBlocked(false);
    setIsTempPasswordExpired(false);
    setIsPermanentPassword(false);
    setTempPwdSentMsg(null);
    
    // Check if it's an email (has @) or a phone number
    const isEmail = data.emailOrPhone.includes("@");
    const emailToTrack = isEmail ? data.emailOrPhone.trim().toLowerCase() : "";
    setAttemptedEmail(emailToTrack);
    
    const credentials = isEmail
      ? { email: data.emailOrPhone, password: data.password }
      : { phone: data.emailOrPhone, password: data.password };

    // Pre-check if account is already blocked
    if (isEmail) {
      try {
        const apiClient = (await import("@/lib/api/client")).default;
        const { data: preCheck } = await apiClient.post<{
          blocked: boolean;
          attempts_remaining: number;
          message?: string;
        }>("/auth/pre-login-check", { email: emailToTrack });

        if (preCheck.blocked) {
          setIsBlocked(true);
          setAttemptsRemaining(0);
          setServerError(
            preCheck.message ||
              "This account has been blocked due to multiple failed login attempts. Please request account reactivation."
          );
          return;
        }
      } catch (e) {
        // Continue if pre-check encounters network issue
      }
    }

    try {
      const { error } = await supabase.auth.signInWithPassword(credentials);

      if (error) {
        let errorMsg = "Incorrect credentials. Please try again.";
        
        // Record failed attempt on backend to track limits
        if (isEmail) {
          try {
            const apiClient = (await import("@/lib/api/client")).default;
            const { data: failResp } = await apiClient.post<{
              blocked: boolean;
              attempts_remaining: number | null;
              message: string;
            }>("/auth/login-failed", { email: emailToTrack });

            if (failResp.blocked) {
              setIsBlocked(true);
              setAttemptsRemaining(0);
              setServerError(failResp.message);
              return;
            } else if (failResp.attempts_remaining !== null) {
              setAttemptsRemaining(failResp.attempts_remaining);
              setServerError(failResp.message);
              return;
            }
          } catch (apiErr) {
            console.error("Failed to record login attempt", apiErr);
          }
        }

        if (error.message.includes("Email not confirmed")) {
          errorMsg = "Please verify your account before logging in. Check your inbox.";
        } else if (error.message) {
          errorMsg = error.message;
        }
        setServerError(errorMsg);
        return;
      }

      // Login succeeded: update backend verification status & reset failed attempts
      const apiClient = (await import("@/lib/api/client")).default;
      try {
        const { data: loginResp } = await apiClient.post<{
          success: boolean;
          must_change_password: boolean;
          is_verified: boolean;
        }>("/auth/login-success", { email: isEmail ? emailToTrack : "" });

        if (loginResp.must_change_password) {
          router.push("/change-password");
          return;
        }
      } catch (loginErr: any) {
        // If temporary password has expired, account is blocked, or login verification fails, stop and sign out
        const errDetail = extractApiErrorMessage(loginErr, "");
        const errStatus = loginErr?.response?.status;
        await supabase.auth.signOut({ scope: "local" }).catch(() => {});
        if (errStatus === 400 || errDetail.toLowerCase().includes("expired")) {
          setIsTempPasswordExpired(true);
          setServerError(
            errDetail ||
              "Your temporary password has expired (valid for 24 hours). Please request a new temporary password below."
          );
          return;
        }
        if (errStatus === 403) {
          setIsBlocked(true);
          setServerError(
            errDetail ||
              "This account has been blocked. Please request account reactivation."
          );
          return;
        }
        setServerError(
          errDetail || "Unable to verify account status. Please try logging in again."
        );
        return;
      }

      const targetUrl = safeRedirect || (isVendorRole ? "/dashboard/vendor/listings/new" : "/dashboard");
      router.push(targetUrl);
    } catch (err: any) {
      console.error("Login fetch error:", err);
      setServerError("Network error: Unable to connect to the server. Please check your internet connection and try again.");
    }
  };

  return (
    <div className="card-surface p-6 sm:p-8">
      {/* Vendor Portal Tab Switcher */}
      {isVendorRole && (
        <div className="mb-6 space-y-3">
          <div className="flex rounded-xl bg-muted p-1 border border-border">
            <div className="flex-1 py-2 text-center text-xs font-bold rounded-lg bg-background text-foreground shadow-sm flex items-center justify-center gap-1.5">
              <HardHat className="h-3.5 w-3.5 text-amber-500" />
              Vendor Log In
            </div>
            <Link
              href="/register?role=vendor"
              className="flex-1 py-2 text-center text-xs font-semibold rounded-lg text-muted-foreground hover:text-foreground transition-colors"
            >
              Register as Vendor
            </Link>
          </div>
          <div className="rounded-xl bg-amber-500/10 border border-amber-500/25 p-3 text-xs flex items-center gap-2 text-amber-600 dark:text-amber-400">
            <span>🚜 Sign in to list and manage your equipment fleet.</span>
          </div>
        </div>
      )}

      <form onSubmit={handleSubmit(onSubmit)} className="space-y-5" noValidate>

        {/* Email or Phone */}
        <div className="space-y-1.5">
          <label htmlFor="emailOrPhone" className="text-sm font-medium text-foreground">
            Email address or Phone number
          </label>
          <input
            id="emailOrPhone"
            type="text"
            autoComplete="username"
            placeholder="you@company.com or +91..."
            suppressHydrationWarning
            {...register("emailOrPhone")}
            className={`w-full rounded-xl border bg-background px-4 py-3 text-sm outline-none transition-all
              focus:ring-2 focus:ring-primary/20 focus:border-primary
              ${errors.emailOrPhone ? "border-destructive" : "border-border"}`}
          />
          {errors.emailOrPhone && (
            <p className="text-xs text-destructive">{errors.emailOrPhone.message}</p>
          )}
        </div>

        {/* Password */}
        <div className="space-y-1.5">
          <div className="flex items-center justify-between">
            <label htmlFor="password" className="text-sm font-medium text-foreground">
              Password
            </label>
            <div className="flex items-center gap-3">
              <Link href="/request-temporary-password" className="text-xs text-muted-foreground hover:text-foreground">
                Temp password expired?
              </Link>
              <Link href="/forgot-password" className="text-xs text-primary hover:underline">
                Forgot password?
              </Link>
            </div>
          </div>
          <div className="relative">
            <input
              id="password"
              type={showPassword ? "text" : "password"}
              autoComplete="current-password"
              placeholder="••••••••"
              suppressHydrationWarning
              {...register("password")}
              className={`w-full rounded-xl border bg-background px-4 py-3 pr-12 text-sm outline-none transition-all
                focus:ring-2 focus:ring-primary/20 focus:border-primary
                ${errors.password ? "border-destructive" : "border-border"}`}
            />
            <button
              type="button"
              onClick={() => setShowPassword(!showPassword)}
              className="absolute right-3.5 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground"
              aria-label={showPassword ? "Hide password" : "Show password"}
            >
              {showPassword ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
            </button>
          </div>
          {errors.password && (
            <p className="text-xs text-destructive">{errors.password.message}</p>
          )}
        </div>

        {/* Server Error & Attempt Warnings */}
        {serverError && isBlocked && (
          <div className="rounded-xl bg-destructive/10 border border-destructive/20 p-4 text-sm text-destructive space-y-3">
            <div className="flex items-start gap-2.5">
              <ShieldAlert className="h-5 w-5 flex-shrink-0 text-destructive mt-0.5" />
              <div>
                <p className="font-semibold text-sm">Account Blocked</p>
                <p className="text-xs mt-0.5 leading-relaxed">{serverError}</p>
              </div>
            </div>
            <div className="pt-1">
              <Link
                href={`/reactivate-account${attemptedEmail ? `?email=${encodeURIComponent(attemptedEmail)}` : ""}`}
                className="inline-flex items-center justify-center w-full px-3 py-2.5 rounded-lg bg-destructive text-white text-xs font-semibold hover:bg-destructive/90 transition shadow-sm"
              >
                Request Account Reactivation via Email OTP →
              </Link>
            </div>
          </div>
        )}

        {isPermanentPassword && (
          <div className="rounded-xl bg-amber-500/10 border border-amber-500/20 p-4 text-xs text-amber-600 dark:text-amber-400 space-y-2">
            <div className="flex items-start gap-2">
              <AlertTriangle className="h-4 w-4 flex-shrink-0 mt-0.5 text-amber-500" />
              <p className="font-semibold">{serverError}</p>
            </div>
            <Link
              href={`/forgot-password${attemptedEmail ? `?email=${encodeURIComponent(attemptedEmail)}` : ""}`}
              className="inline-flex items-center gap-1 font-semibold text-primary underline hover:opacity-80"
            >
              Go to Reset Password (OTP) →
            </Link>
          </div>
        )}

        {!isPermanentPassword && isTempPasswordExpired && (
          <div className="rounded-xl bg-amber-500/10 border border-amber-500/25 p-4 text-xs text-amber-600 dark:text-amber-400 space-y-3">
            <div className="flex items-start gap-2.5">
              <Clock className="h-4 w-4 flex-shrink-0 mt-0.5 text-amber-500" />
              <div className="space-y-1">
                <p className="font-semibold text-sm">Temporary Password Expired</p>
                <p className="leading-relaxed">
                  {tempPwdSentMsg || serverError || "Your temporary password was valid for 24 hours and has expired. You can request a fresh one to be sent to your email."}
                </p>
              </div>
            </div>
            {!tempPwdSentMsg ? (
              <div className="pt-1 flex flex-col sm:flex-row gap-2">
                <button
                  type="button"
                  onClick={handleQuickRequestTempPwd}
                  disabled={isRequestingTempPwd || !attemptedEmail}
                  className="inline-flex items-center justify-center px-3 py-2 rounded-lg bg-amber-500 text-black text-xs font-semibold hover:bg-amber-400 transition cursor-pointer"
                >
                  {isRequestingTempPwd ? (
                    <><Loader2 className="h-3.5 w-3.5 animate-spin mr-1.5" /> Sending...</>
                  ) : (
                    "Email Me a Fresh Temporary Password →"
                  )}
                </button>
                <Link
                  href={`/request-temporary-password${attemptedEmail ? `?email=${encodeURIComponent(attemptedEmail)}` : ""}`}
                  className="inline-flex items-center justify-center px-3 py-2 rounded-lg border border-border bg-background text-xs font-medium hover:bg-muted transition text-foreground"
                >
                  Request Form
                </Link>
              </div>
            ) : (
              <div className="rounded-lg bg-emerald-500/10 border border-emerald-500/20 p-2.5 text-emerald-600 dark:text-emerald-400 font-medium space-y-2">
                <p>✅ {tempPwdSentMsg} Check your inbox and spam folder.</p>
                <Link
                  href={`/request-temporary-password?email=${encodeURIComponent(attemptedEmail)}&step=otp&otp_sent=true`}
                  className="inline-flex items-center gap-1 text-xs font-semibold text-emerald-700 dark:text-emerald-300 underline hover:opacity-80"
                >
                  Enter Verification Code →
                </Link>
              </div>
            )}
          </div>
        )}

        {serverError && !isBlocked && !isTempPasswordExpired && !isPermanentPassword && attemptsRemaining !== null && attemptsRemaining < 4 && (
          <div className="rounded-xl bg-amber-500/10 border border-amber-500/20 p-3.5 text-xs text-amber-500 flex items-start gap-2.5">
            <AlertTriangle className="h-4 w-4 flex-shrink-0 mt-0.5 text-amber-500" />
            <div className="space-y-1">
              <p className="font-semibold text-amber-500">{serverError}</p>
              <p className="text-[11px] text-amber-500/80 leading-relaxed">
                Security Warning: After 4 failed attempts, your account will be automatically blocked to prevent unauthorized access.
              </p>
            </div>
          </div>
        )}

        {serverError && !isBlocked && !isTempPasswordExpired && !isPermanentPassword && (attemptsRemaining === null || attemptsRemaining >= 4) && (
          <div className="rounded-xl bg-destructive/10 border border-destructive/20 px-4 py-3 text-sm text-destructive">
            {serverError}
          </div>
        )}

        {/* Submit */}
        <Button
          type="submit"
          className="w-full btn-amber-glow"
          size="lg"
          disabled={isSubmitting}
        >
          {isSubmitting ? (
            <><Loader2 className="h-4 w-4 animate-spin" /> Logging in...</>
          ) : (
            "Log In"
          )}
        </Button>

        {/* Divider */}
        <div className="relative my-6">
          <div className="absolute inset-0 flex items-center">
            <div className="w-full border-t border-border"></div>
          </div>
          <div className="relative flex justify-center text-xs uppercase">
            <span className="bg-card px-2 text-muted-foreground">or continue with</span>
          </div>
        </div>

        {/* Google OAuth */}
        <Button
          type="button"
          variant="outline"
          className="w-full"
          onClick={async () => {
            await supabase.auth.signInWithOAuth({
              provider: "google",
              options: { redirectTo: `${window.location.origin}/auth/callback` },
            });
          }}
        >
          <svg className="h-4 w-4 mr-2" viewBox="0 0 24 24">
            <path d="M22.56 12.25c0-.78-.07-1.53-.2-2.25H12v4.26h5.92c-.26 1.37-1.04 2.53-2.21 3.31v2.77h3.57c2.08-1.92 3.28-4.74 3.28-8.09z" fill="#4285F4"/>
            <path d="M12 23c2.97 0 5.46-.98 7.28-2.66l-3.57-2.77c-.98.66-2.23 1.06-3.71 1.06-2.86 0-5.29-1.93-6.16-4.53H2.18v2.84C3.99 20.53 7.7 23 12 23z" fill="#34A853"/>
            <path d="M5.84 14.09c-.22-.66-.35-1.36-.35-2.09s.13-1.43.35-2.09V7.07H2.18C1.43 8.55 1 10.22 1 12s.43 3.45 1.18 4.93l2.85-2.22.81-.62z" fill="#FBBC05"/>
            <path d="M12 5.38c1.62 0 3.06.56 4.21 1.64l3.15-3.15C17.45 2.09 14.97 1 12 1 7.7 1 3.99 3.47 2.18 7.07l3.66 2.84c.87-2.6 3.3-4.53 6.16-4.53z" fill="#EA4335"/>
          </svg>
          Continue with Google
        </Button>
      </form>

      {isVendorRole ? (
        <p className="text-center text-xs text-muted-foreground pt-4 border-t border-border mt-5">
          Want to list machinery but don&apos;t have an account?{" "}
          <Link href="/register?role=vendor" className="text-primary hover:underline font-semibold block sm:inline mt-1 sm:mt-0">
            Request Vendor Access & List Free →
          </Link>
        </p>
      ) : (
        <p className="text-center text-xs text-muted-foreground pt-4 border-t border-border mt-5">
          Own heavy equipment?{" "}
          <Link href="/login?role=vendor" className="text-primary hover:underline font-semibold">
            Vendor Sign In / Register to List Machines →
          </Link>
        </p>
      )}
    </div>
  );
}
