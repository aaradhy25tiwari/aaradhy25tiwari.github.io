"use client";

import { useState, useEffect } from "react";
import { useParams } from "next/navigation";
import Link from "next/link";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeft,
  Loader2,
  AlertTriangle,
  Calendar,
  MapPin,
  Building2,
  MessageSquare,
  Mail,
  Send,
  CheckCircle2,
} from "lucide-react";
import apiClient, { extractApiErrorMessage } from "@/lib/api/client";
import { formatDate, formatRelativeTime, cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import type { CounterOfferItem } from "@/types/enquiry";

interface AdminEnquiryDetail {
  id: string;
  enquiry_number?: string | null;
  requirement_type: string;
  status: string;
  machine_title?: string | null;
  customer_name?: string | null;
  customer_email?: string | null;
  customer_phone?: string | null;
  customer_company?: string | null;
  vendor_name?: string | null;
  vendor_email?: string | null;
  vendor_phone?: string | null;
  location_of_use?: string | null;
  pincode?: string | null;
  required_from?: string | null;
  duration_unit?: string | null;
  duration_value?: number | null;
  required_duration_days?: number | null;
  message?: string | null;
  created_at?: string | null;
  negotiation_offers?: CounterOfferItem[];
  messages: {
    id: string;
    sender_id: string;
    sender_role?: string;
    message_text: string;
    created_at?: string | null;
  }[];
}

function isDummyTestEmail(email?: string | null): boolean {
  if (!email) return false;
  const lower = email.trim().toLowerCase();
  return lower.endsWith(".test") || lower.endsWith(".invalid") || lower.endsWith(".localhost");
}

export default function AdminEnquiryDetailPage() {
  const params = useParams();
  const id = params?.id as string;
  const queryClient = useQueryClient();

  const [recipient, setRecipient] = useState<"customer" | "vendor" | "both" | "custom">("customer");
  const [customEmail, setCustomEmail] = useState("");
  const [subject, setSubject] = useState("");
  const [emailMessage, setEmailMessage] = useState("");
  const [updateStatus, setUpdateStatus] = useState<"" | "pending" | "replied" | "closed">("");
  const [emailSuccess, setEmailSuccess] = useState<string | null>(null);
  const [emailError, setEmailError] = useState<string | null>(null);

  const { data: enquiry, isLoading, isError } = useQuery<AdminEnquiryDetail>({
    queryKey: ["admin-enquiry", id],
    queryFn: async () => {
      const { data } = await apiClient.get<AdminEnquiryDetail>(`/admin/enquiries/${id}`);
      return data;
    },
    enabled: !!id,
  });

  useEffect(() => {
    if (!enquiry) return;
    const refTag = enquiry.enquiry_number ? `[${enquiry.enquiry_number}] ` : "";
    const title = enquiry.machine_title || "Equipment Enquiry";
    if (!subject) {
      setSubject(`Update on your enquiry ${refTag}— ${title}`.slice(0, 180));
    }
    if (enquiry.vendor_email && isDummyTestEmail(enquiry.vendor_email) && enquiry.customer_email && !isDummyTestEmail(enquiry.customer_email)) {
      setRecipient("customer");
    }
  }, [enquiry]);

  const statusMutation = useMutation({
    mutationFn: async (nextStatus: "pending" | "replied" | "closed") => {
      const { data } = await apiClient.patch(`/admin/enquiries/${id}/status`, { status: nextStatus });
      return data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["admin-enquiry", id] });
      queryClient.invalidateQueries({ queryKey: ["admin-enquiries"] });
    },
  });

  const sendEmailMutation = useMutation({
    mutationFn: async () => {
      const { data } = await apiClient.post<{
        success: boolean;
        sent_to: string[];
        failed: { email: string; reason: string }[];
        provider?: string | null;
      }>(`/admin/enquiries/${id}/send-email`, {
        recipient,
        custom_email: recipient === "custom" ? customEmail.trim() : undefined,
        subject: subject.trim(),
        message: emailMessage.trim(),
        update_status: updateStatus || undefined,
      });
      return data;
    },
    onMutate: () => {
      setEmailSuccess(null);
      setEmailError(null);
    },
    onSuccess: (res) => {
      const provText = res.provider ? ` via ${res.provider}` : "";
      const warnText = res.failed?.length
        ? ` (Skipped/failed: ${res.failed.map((f) => `${f.email} — ${f.reason}`).join("; ")})`
        : "";
      setEmailSuccess(`Email sent to ${res.sent_to.join(", ")}${provText}.${warnText}`);
      setEmailMessage("");
      queryClient.invalidateQueries({ queryKey: ["admin-enquiry", id] });
      queryClient.invalidateQueries({ queryKey: ["admin-enquiries"] });
    },
    onError: (err) => {
      setEmailError(extractApiErrorMessage(err, "Failed to send email."));
    },
  });

  const applyTemplate = (kind: "vendor_alert" | "customer_update") => {
    if (!enquiry) return;
    const ref = enquiry.enquiry_number || "your enquiry";
    const title = enquiry.machine_title || "equipment";
    if (kind === "vendor_alert") {
      setRecipient("vendor");
      setSubject(`Action Required [${ref}]: New customer enquiry for ${title}`.slice(0, 180));
      setEmailMessage(
        `You have a customer enquiry from ${enquiry.customer_name || "a buyer"}${enquiry.customer_company ? ` (${enquiry.customer_company})` : ""} regarding "${title}".\n\nPlease log in to your vendor dashboard to respond with pricing and availability.`
      );
    } else {
      setRecipient("customer");
      setSubject(`Update on your enquiry [${ref}]: ${title}`.slice(0, 180));
      setEmailMessage(
        `We are reviewing your enquiry (${ref}) for "${title}" and coordinating with the equipment partner. We will update you shortly.`
      );
    }
  };

  if (isLoading) {
    return (
      <div className="flex items-center justify-center py-16 text-muted-foreground">
        <Loader2 className="h-6 w-6 animate-spin" />
      </div>
    );
  }

  if (isError || !enquiry) {
    return (
      <div className="space-y-4">
        <Link href="/admin/enquiries" className="inline-flex items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground">
          <ArrowLeft className="h-4 w-4" />
          Back to enquiries
        </Link>
        <div className="rounded-2xl border border-destructive/30 bg-destructive/10 p-6 text-center text-destructive space-y-2">
          <AlertTriangle className="mx-auto h-6 w-6" />
          <p className="text-sm font-medium">Failed to load enquiry details.</p>
        </div>
      </div>
    );
  }

  const selectedDummyEmails = [
    (recipient === "customer" || recipient === "both") && isDummyTestEmail(enquiry.customer_email)
      ? enquiry.customer_email
      : null,
    (recipient === "vendor" || recipient === "both") && isDummyTestEmail(enquiry.vendor_email)
      ? enquiry.vendor_email
      : null,
  ].filter(Boolean) as string[];

  return (
    <div className="space-y-6 pb-8">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="space-y-1 min-w-0">
          <Link href="/admin/enquiries" className="inline-flex items-center gap-1.5 text-xs text-muted-foreground hover:text-foreground">
            <ArrowLeft className="h-3.5 w-3.5" />
            All enquiries
          </Link>
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="text-xl font-semibold break-words">{enquiry.machine_title || "General Equipment Procurement"}</h1>
            {enquiry.enquiry_number && (
              <span className="rounded bg-muted px-2 py-0.5 font-mono text-xs text-muted-foreground">
                {enquiry.enquiry_number}
              </span>
            )}
          </div>
        </div>
        <div className="flex items-center gap-2">
          <span
            className={cn(
              "rounded-full px-3 py-1 text-xs font-medium capitalize",
              enquiry.status === "pending" && "bg-amber-500/10 text-amber-500",
              enquiry.status === "replied" && "bg-blue-500/10 text-blue-500",
              enquiry.status === "closed" && "bg-muted text-muted-foreground"
            )}
          >
            {enquiry.status}
          </span>
          <select
            aria-label="Update enquiry status"
            value={enquiry.status}
            disabled={statusMutation.isPending}
            onChange={(e) => statusMutation.mutate(e.target.value as "pending" | "replied" | "closed")}
            className="rounded-lg border border-border bg-background px-2.5 py-1 text-xs"
          >
            <option value="pending">Pending</option>
            <option value="replied">Replied</option>
            <option value="closed">Closed</option>
          </select>
        </div>
      </div>

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        <div className="rounded-2xl border border-border bg-card p-4 space-y-1.5">
          <p className="text-xs font-medium uppercase tracking-wider text-muted-foreground">Customer</p>
          <p className="font-medium">{enquiry.customer_name || "Unknown"}</p>
          {enquiry.customer_company && (
            <p className="flex items-center gap-1.5 text-xs text-muted-foreground">
              <Building2 className="h-3.5 w-3.5" /> {enquiry.customer_company}
            </p>
          )}
          {enquiry.customer_email && <p className="text-xs text-muted-foreground break-all">{enquiry.customer_email}</p>}
          {enquiry.customer_phone && <p className="text-xs text-muted-foreground">{enquiry.customer_phone}</p>}
        </div>

        <div className="rounded-2xl border border-border bg-card p-4 space-y-1.5">
          <p className="text-xs font-medium uppercase tracking-wider text-muted-foreground">Vendor</p>
          <p className="font-medium">{enquiry.vendor_name || "Platform Sourcing"}</p>
          {enquiry.vendor_email && (
            <div className="flex flex-wrap items-center gap-1.5">
              <p className="text-xs text-muted-foreground break-all">{enquiry.vendor_email}</p>
              {isDummyTestEmail(enquiry.vendor_email) && (
                <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-medium text-amber-500">
                  Test domain (non-deliverable)
                </span>
              )}
            </div>
          )}
          {enquiry.vendor_phone && <p className="text-xs text-muted-foreground">{enquiry.vendor_phone}</p>}
        </div>
      </div>

      <div className="rounded-2xl border border-border bg-card p-4 space-y-3">
        <div className="flex flex-wrap gap-4 text-xs text-muted-foreground">
          <span className="capitalize">Type: <strong className="text-foreground">{enquiry.requirement_type}</strong></span>
          {enquiry.location_of_use && (
            <span className="flex items-center gap-1">
              <MapPin className="h-3.5 w-3.5" />
              {enquiry.location_of_use}{enquiry.pincode ? ` (${enquiry.pincode})` : ""}
            </span>
          )}
          {enquiry.required_from && (
            <span className="flex items-center gap-1">
              <Calendar className="h-3.5 w-3.5" />
              From {formatDate(enquiry.required_from)}
            </span>
          )}
          {enquiry.duration_value && enquiry.duration_unit && (
            <span>Duration: {enquiry.duration_value} {enquiry.duration_unit}</span>
          )}
        </div>
        {enquiry.message && (
          <div className="rounded-xl bg-muted/40 p-3 text-sm leading-relaxed">
            {enquiry.message}
          </div>
        )}
      </div>

      {/* Send Email / Follow-Up */}
      <div className="rounded-2xl border border-border bg-card p-4 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Mail className="h-4 w-4 text-primary" />
            <h2 className="text-sm font-semibold">Send Follow-Up Email</h2>
          </div>
          <div className="flex flex-wrap gap-1.5">
            <Button type="button" variant="outline" size="sm" onClick={() => applyTemplate("vendor_alert")}>
              Vendor Alert Template
            </Button>
            <Button type="button" variant="outline" size="sm" onClick={() => applyTemplate("customer_update")}>
              Customer Update Template
            </Button>
          </div>
        </div>

        <form
          onSubmit={(e) => {
            e.preventDefault();
            sendEmailMutation.mutate();
          }}
          className="space-y-3"
        >
          <div className="space-y-1.5">
            <span className="text-xs font-medium text-muted-foreground">Recipient</span>
            <div className="flex flex-wrap gap-2">
              {([
                { key: "customer", label: "Customer" },
                { key: "vendor", label: "Vendor" },
                { key: "both", label: "Both" },
                { key: "custom", label: "Custom Email" },
              ] as const).map((opt) => (
                <button
                  key={opt.key}
                  type="button"
                  onClick={() => setRecipient(opt.key)}
                  className={cn(
                    "rounded-lg border px-3 py-1.5 text-xs font-medium transition",
                    recipient === opt.key
                      ? "border-primary bg-primary/10 text-primary"
                      : "border-border bg-background text-muted-foreground hover:text-foreground"
                  )}
                >
                  {opt.label}
                </button>
              ))}
            </div>
          </div>

          {recipient === "custom" && (
            <div className="space-y-1">
              <label htmlFor="admin-custom-email" className="text-xs font-medium text-muted-foreground">
                Recipient Email Address
              </label>
              <input
                id="admin-custom-email"
                type="email"
                required
                value={customEmail}
                onChange={(e) => setCustomEmail(e.target.value)}
                placeholder="partner@company.com"
                className="w-full rounded-xl border border-border bg-background px-3 py-2 text-sm outline-none focus:border-primary"
              />
            </div>
          )}

          {selectedDummyEmails.length > 0 && (
            <div className="rounded-xl border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-amber-500">
              Note: {selectedDummyEmails.join(", ")} uses a reserved test domain and cannot receive real emails. Choose Customer or Custom Email to deliver an actual email.
            </div>
          )}

          <div className="space-y-1">
            <label htmlFor="admin-email-subject" className="text-xs font-medium text-muted-foreground">
              Subject
            </label>
            <input
              id="admin-email-subject"
              type="text"
              required
              minLength={3}
              maxLength={200}
              value={subject}
              onChange={(e) => setSubject(e.target.value)}
              placeholder="Email subject"
              className="w-full rounded-xl border border-border bg-background px-3 py-2 text-sm outline-none focus:border-primary"
            />
          </div>

          <div className="space-y-1">
            <label htmlFor="admin-email-message" className="text-xs font-medium text-muted-foreground">
              Message
            </label>
            <textarea
              id="admin-email-message"
              required
              minLength={5}
              rows={4}
              value={emailMessage}
              onChange={(e) => setEmailMessage(e.target.value)}
              placeholder="Write your update, quotation follow-up, or vendor reminder..."
              className="w-full rounded-xl border border-border bg-background px-3 py-2 text-sm outline-none focus:border-primary resize-y"
            />
          </div>

          <div className="flex flex-wrap items-center justify-between gap-3">
            <select
              aria-label="Status after sending email"
              value={updateStatus}
              onChange={(e) => setUpdateStatus(e.target.value as "" | "pending" | "replied" | "closed")}
              className="rounded-lg border border-border bg-background px-2.5 py-1.5 text-xs"
            >
              <option value="">Keep current status</option>
              <option value="replied">Mark status as Replied</option>
              <option value="closed">Mark status as Closed</option>
            </select>

            <Button
              type="submit"
              disabled={sendEmailMutation.isPending || subject.trim().length < 3 || emailMessage.trim().length < 5}
            >
              {sendEmailMutation.isPending ? (
                <><Loader2 className="mr-2 h-4 w-4 animate-spin" /> Sending...</>
              ) : (
                <><Send className="mr-2 h-4 w-4" /> Send Email</>
              )}
            </Button>
          </div>

          {emailSuccess && (
            <div className="flex items-start gap-2 rounded-xl border border-emerald-500/30 bg-emerald-500/10 p-3 text-xs text-emerald-500">
              <CheckCircle2 className="h-4 w-4 shrink-0 mt-0.5" />
              <span>{emailSuccess}</span>
            </div>
          )}

          {emailError && (
            <div className="flex items-start gap-2 rounded-xl border border-destructive/30 bg-destructive/10 p-3 text-xs text-destructive">
              <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5" />
              <span>{emailError}</span>
            </div>
          )}
        </form>
      </div>

      {enquiry.negotiation_offers && enquiry.negotiation_offers.length > 0 && (
        <div className="rounded-2xl border border-border bg-card p-4 space-y-3">
          <h2 className="text-sm font-semibold">Negotiation Offers</h2>
          <div className="space-y-2">
            {enquiry.negotiation_offers.map((offer) => (
              <div key={offer.id} className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-border/70 p-3 text-xs">
                <div>
                  <span className="font-medium capitalize">{offer.sender_role}</span>{" "}
                  proposed <strong>₹{offer.proposed_rate.toLocaleString("en-IN")}</strong> / {offer.rate_unit}
                  {offer.terms_note && <p className="mt-1 text-muted-foreground">{offer.terms_note}</p>}
                </div>
                <span className="rounded-full bg-muted px-2 py-0.5 capitalize font-medium">{offer.status}</span>
              </div>
            ))}
          </div>
        </div>
      )}

      <div className="rounded-2xl border border-border bg-card p-4 space-y-3">
        <div className="flex items-center gap-2">
          <MessageSquare className="h-4 w-4 text-muted-foreground" />
          <h2 className="text-sm font-semibold">Thread Messages ({enquiry.messages.length})</h2>
        </div>
        {enquiry.messages.length === 0 ? (
          <p className="text-xs text-muted-foreground">No replies in this thread yet.</p>
        ) : (
          <div className="space-y-2">
            {enquiry.messages.map((m) => (
              <div key={m.id} className="rounded-xl bg-muted/40 p-3 text-sm space-y-1">
                <div className="flex items-center justify-between text-xs text-muted-foreground">
                  <span className="font-medium capitalize text-foreground">{m.sender_role || "participant"}</span>
                  {m.created_at && <span>{formatRelativeTime(m.created_at)}</span>}
                </div>
                <p className="whitespace-pre-wrap">{m.message_text}</p>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
