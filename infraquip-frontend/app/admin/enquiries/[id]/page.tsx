"use client";

import { useParams } from "next/navigation";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, Loader2, AlertTriangle, Calendar, MapPin, Building2, MessageSquare } from "lucide-react";
import apiClient from "@/lib/api/client";
import { formatDate, formatRelativeTime, cn } from "@/lib/utils";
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

export default function AdminEnquiryDetailPage() {
  const params = useParams();
  const id = params?.id as string;

  const { data: enquiry, isLoading, isError } = useQuery<AdminEnquiryDetail>({
    queryKey: ["admin-enquiry", id],
    queryFn: async () => {
      const { data } = await apiClient.get<AdminEnquiryDetail>(`/admin/enquiries/${id}`);
      return data;
    },
    enabled: !!id,
  });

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

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="space-y-1">
          <Link href="/admin/enquiries" className="inline-flex items-center gap-1.5 text-xs text-muted-foreground hover:text-foreground">
            <ArrowLeft className="h-3.5 w-3.5" />
            All enquiries
          </Link>
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="text-xl font-semibold">{enquiry.machine_title || "General Equipment Procurement"}</h1>
            {enquiry.enquiry_number && (
              <span className="rounded bg-muted px-2 py-0.5 font-mono text-xs text-muted-foreground">
                {enquiry.enquiry_number}
              </span>
            )}
          </div>
        </div>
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
          {enquiry.customer_email && <p className="text-xs text-muted-foreground">{enquiry.customer_email}</p>}
          {enquiry.customer_phone && <p className="text-xs text-muted-foreground">{enquiry.customer_phone}</p>}
        </div>

        <div className="rounded-2xl border border-border bg-card p-4 space-y-1.5">
          <p className="text-xs font-medium uppercase tracking-wider text-muted-foreground">Vendor</p>
          <p className="font-medium">{enquiry.vendor_name || "Platform Sourcing"}</p>
          {enquiry.vendor_email && <p className="text-xs text-muted-foreground">{enquiry.vendor_email}</p>}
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
