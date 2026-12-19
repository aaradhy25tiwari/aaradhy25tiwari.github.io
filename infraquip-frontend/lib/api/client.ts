import axios, { AxiosError, AxiosInstance, AxiosRequestConfig } from "axios";
import { getSupabaseClient } from "@/lib/supabase/client";
import { redirectIfProtectedPath } from "@/lib/auth/redirect";

// Ensure server-side rendering uses an absolute URL for the API
const isServer = typeof window === "undefined";
const apiBase = process.env.NEXT_PUBLIC_API_URL || "/api/v1";
const baseURL = isServer && apiBase.startsWith("/") 
  ? `http://127.0.0.1:8000${apiBase}`
  : apiBase;

console.log("API URL IS:", baseURL);

const apiClient: AxiosInstance = axios.create({
  baseURL,
  timeout: 60000,
  headers: {
    "Content-Type": "application/json",
    Accept: "application/json",
  },
});

// ── Request Interceptor: attach Supabase JWT ──────────────────
apiClient.interceptors.request.use(async (config) => {
  try {
    const supabase = getSupabaseClient();
    const { data: { session } } = await supabase.auth.getSession();
    if (session?.access_token) {
      config.headers.Authorization = `Bearer ${session.access_token}`;
    }
  } catch {
    // No session, proceed unauthenticated (guest mode)
  }
  return config;
});

// Mutex promise to deduplicate concurrent refresh attempts
let refreshPromise: Promise<string | null> | null = null;

async function getRefreshedToken(): Promise<string | null> {
  if (!refreshPromise) {
    refreshPromise = (async () => {
      try {
        const supabase = getSupabaseClient();
        const { data: { session } } = await supabase.auth
          .getSession()
          .catch(() => ({ data: { session: null }, error: null }));

        if (!session) {
          redirectIfProtectedPath();
          return null;
        }

        const { data, error } = await supabase.auth
          .refreshSession()
          .catch((err) => ({ data: { session: null }, error: err }));

        if (!error && data?.session?.access_token) {
          return data.session.access_token;
        }

        // Refresh failed or token invalid — clean up session and notify auth subscribers
        try {
          await supabase.auth.signOut({ scope: "local" });
        } catch {
          /* ignore */
        }

        redirectIfProtectedPath();
        return null;
      } catch (e) {
        console.debug("Session refresh exception caught:", e);
        try {
          const supabase = getSupabaseClient();
          await supabase.auth.signOut({ scope: "local" });
        } catch {
          /* ignore */
        }
        redirectIfProtectedPath();
        return null;
      } finally {
        refreshPromise = null;
      }
    })();
  }
  return refreshPromise;
}

// ── Response Interceptor: normalize errors ────────────────────
apiClient.interceptors.response.use(
  (response) => response,
  async (error: AxiosError<{ detail: string | { msg: string; loc?: (string | number)[] }[] }>) => {
    const status = error.response?.status;
    const originalConfig = error.config as (AxiosRequestConfig & { _retry?: boolean }) | undefined;

    // Token expired / Unauthorized — attempt single-flight refresh
    if (status === 401) {
      if (originalConfig && !originalConfig._retry) {
        originalConfig._retry = true;
        const newToken = await getRefreshedToken();
        if (newToken) {
          originalConfig.headers = {
            ...originalConfig.headers,
            Authorization: `Bearer ${newToken}`,
          };
          return apiClient(originalConfig);
        }
      } else if (originalConfig?._retry) {
        // Terminal 401: user account rejected even with refreshed session
        try {
          const supabase = getSupabaseClient();
          await supabase.auth.signOut({ scope: "local" });
        } catch {
          /* ignore */
        }
        redirectIfProtectedPath();
      }
    }

    // Normalize error message
    const detail = error.response?.data?.detail;
    let message = "Something went wrong. Please try again.";

    if (typeof detail === "string") {
      message = detail;
    } else if (Array.isArray(detail) && detail.length > 0) {
      const first = detail[0];
      const rawMsg = typeof first?.msg === "string" ? first.msg.replace(/^Value error,\s*/i, "").trim() : "";
      const rawLoc = Array.isArray(first?.loc) ? first.loc[first.loc.length - 1] : null;
      const fieldLabel =
        typeof rawLoc === "string" && rawLoc !== "body"
          ? rawLoc.replace(/_/g, " ").replace(/\b\w/g, (c: string) => c.toUpperCase())
          : null;
      message = fieldLabel && rawMsg ? `${fieldLabel}: ${rawMsg}` : (rawMsg || message);
    } else if (error.message === "Network Error" || error.message === "Failed to fetch") {
      message = "Unable to connect. Please check your internet connection.";
    } else if (error.code === "ECONNABORTED") {
      message = "Request timed out. Please try again.";
    }

    const normalizedError = Object.assign(new Error(message), {
      response: error.response,
      status: status,
      code: error.code,
    });

    return Promise.reject(normalizedError);
  }
);

/**
 * Safely extract a displayable string error message from an API error (handles
 * string details, FastAPI 422 validation object/detail arrays, and standard Errors).
 */
export function extractApiErrorMessage(err: unknown, fallback = "Something went wrong. Please try again."): string {
  const anyErr = err as {
    response?: { data?: { detail?: unknown } };
    message?: unknown;
  };
  const detail = anyErr?.response?.data?.detail;
  if (typeof detail === "string" && detail.trim()) {
    return detail.trim();
  }
  if (Array.isArray(detail) && detail.length > 0) {
    const msgs = detail
      .map((item) => {
        if (typeof item === "string") return item.trim();
        if (item && typeof item === "object" && "msg" in item && typeof (item as { msg?: unknown }).msg === "string") {
          return (item as { msg: string }).msg.trim();
        }
        return null;
      })
      .filter((v): v is string => Boolean(v && v.trim()));
    if (msgs.length > 0) {
      return msgs.join("; ");
    }
  }
  if (typeof anyErr?.message === "string" && anyErr.message.trim()) {
    return anyErr.message.trim();
  }
  return fallback;
}

export default apiClient;
