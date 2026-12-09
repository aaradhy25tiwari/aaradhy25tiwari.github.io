"use client";

import { useState } from "react";
import { useMutation, useQueryClient, type QueryKey } from "@tanstack/react-query";
import { Check, FileSpreadsheet, Loader2, Send, X } from "lucide-react";
import apiClient from "@/lib/api/client";
import { formatDate } from "@/lib/utils";
import type { CounterOfferItem, ListedRatesSummary } from "@/types/enquiry";

interface NegotiationSheetProps {
  enquiryId: string;
  requirementType?: string;
  listedRates?: ListedRatesSummary | null;
  offers?: CounterOfferItem[];
  currentUserRole: "vendor" | "customer";
  invalidateKeys: QueryKey[];
}

const RATE_UNIT_LABELS: Record<string, string> = {
  hourly: "Hourly",
  daily: "Daily",
  weekly: "Weekly",
  monthly: "Monthly",
  sale: "Sale Price",
};

function buildScopeRows(
  rentalTermSheet?: Record<string, string | boolean | number | null | undefined> | null
): Array<[string, string]> {
  if (!rentalTermSheet) return [];
  const rows: Array<[string, string]> = [];
  if (rentalTermSheet.operators_included !== undefined) {
    rows.push(["Operator Salary", rentalTermSheet.operators_included ? "Vendor Scope (Included)" : "Client Scope (Excluded)"]);
  }
  if (rentalTermSheet.operator_food) {
    const val = String(rentalTermSheet.operator_food);
    rows.push(["Operator Food", val === "vendor_provided" ? "Vendor Scope" : val === "customer_provides" ? "Client Scope" : "Not Applicable"]);
  }
  if (rentalTermSheet.operator_accommodation) {
    const val = String(rentalTermSheet.operator_accommodation);
    rows.push(["Operator Accommodation", val === "vendor_provided" ? "Vendor Scope" : val === "customer_provides" ? "Client Scope" : "Not Applicable"]);
  }
  if (rentalTermSheet.fuel_included !== undefined) {
    rows.push(["Fuel", rentalTermSheet.fuel_included ? "Vendor Scope (Wet Lease)" : "Client Scope (Dry Lease)"]);
  }
  if (rentalTermSheet.mob_demob_type) {
    const val = String(rentalTermSheet.mob_demob_type);
    rows.push([
      "Mobilization / Demobilization",
      val === "free_over_3months" ? "Vendor Scope (Free > 3 mos)" : val === "fixed_charge" ? "Fixed Lump-Sum Charge" : "Client Scope (Actuals)",
    ]);
  }
  if (rentalTermSheet.maintenance_scope) {
    const val = String(rentalTermSheet.maintenance_scope);
    rows.push([
      "Routine Maintenance",
      val === "vendor_scope" ? "Vendor Scope" : val === "client_scope" ? "Client Scope" : "Shared (Routine Client / Major Vendor)",
    ]);
  }
  if (rentalTermSheet.security_deposit_months !== undefined && rentalTermSheet.security_deposit_months !== null) {
    rows.push(["Security Deposit", `${rentalTermSheet.security_deposit_months} month(s)`]);
  }
  if (rentalTermSheet.advance_rent_months !== undefined && rentalTermSheet.advance_rent_months !== null) {
    rows.push(["Advance Rent", `${rentalTermSheet.advance_rent_months} month(s)`]);
  }
  return rows;
}

function formatCurrency(val?: number | null): string {
  if (val === null || val === undefined) return "—";
  return `₹${Number(val).toLocaleString("en-IN")}`;
}

function getListedRateForUnit(
  listedRates: ListedRatesSummary | null | undefined,
  unit: string
): number | null {
  if (!listedRates) return null;
  switch (unit) {
    case "hourly":
      return listedRates.rental_price_hourly ?? null;
    case "daily":
      return listedRates.rental_price_daily ?? null;
    case "weekly":
      return listedRates.rental_price_weekly ?? null;
    case "monthly":
      return listedRates.rental_price_monthly ?? null;
    case "sale":
      return listedRates.purchase_price ?? null;
    default:
      return null;
  }
}

function extractErrorMessage(err: unknown, fallback: string): string {
  const anyErr = err as {
    response?: { data?: { detail?: unknown } };
    message?: unknown;
  };
  const detail = anyErr?.response?.data?.detail;
  if (typeof detail === "string" && detail.trim()) {
    return detail;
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
    return anyErr.message;
  }
  return fallback;
}

export function NegotiationSheet({
  enquiryId,
  requirementType,
  listedRates,
  offers = [],
  currentUserRole,
  invalidateKeys,
}: NegotiationSheetProps) {
  const queryClient = useQueryClient();
  const defaultUnit =
    requirementType === "buy" || (listedRates?.purchase_price && !listedRates?.rental_price_monthly && !listedRates?.rental_price_daily)
      ? "sale"
      : listedRates?.rental_price_monthly
        ? "monthly"
        : listedRates?.rental_price_daily
          ? "daily"
          : listedRates?.rental_price_weekly
            ? "weekly"
            : listedRates?.rental_price_hourly
              ? "hourly"
              : "monthly";

  const [showForm, setShowForm] = useState(false);
  const [proposedRate, setProposedRate] = useState("");
  const [rateUnit, setRateUnit] = useState<"hourly" | "daily" | "weekly" | "monthly" | "sale">(defaultUnit);
  const [durationValue, setDurationValue] = useState("");
  const [durationUnit, setDurationUnit] = useState("months");
  const [termsNote, setTermsNote] = useState("");
  const [formError, setFormError] = useState<string | null>(null);
  const [respondError, setRespondError] = useState<string | null>(null);

  const invalidateAll = () => {
    for (const key of invalidateKeys) {
      queryClient.invalidateQueries({ queryKey: key });
    }
  };

  const createOfferMutation = useMutation({
    mutationFn: async () => {
      const rateNum = Number(proposedRate);
      if (!Number.isFinite(rateNum) || rateNum <= 0) {
        throw new Error("Enter a valid positive rate");
      }
      const durNum = durationValue.trim() ? Number(durationValue) : undefined;
      await apiClient.post(`/enquiries/${enquiryId}/counter-offer`, {
        proposed_rate: rateNum,
        rate_unit: rateUnit,
        duration_value: durNum && Number.isFinite(durNum) && durNum > 0 ? durNum : undefined,
        duration_unit: durNum && Number.isFinite(durNum) && durNum > 0 ? durationUnit : undefined,
        terms_note: termsNote.trim() || undefined,
      });
    },
    onSuccess: () => {
      setProposedRate("");
      setDurationValue("");
      setTermsNote("");
      setFormError(null);
      setShowForm(false);
      invalidateAll();
    },
    onError: (err: unknown) => {
      setFormError(extractErrorMessage(err, "Could not submit counter-offer"));
    },
  });

  const respondMutation = useMutation({
    mutationFn: async ({ offerId, action }: { offerId: string; action: "accept" | "reject" }) => {
      await apiClient.patch(`/enquiries/${enquiryId}/counter-offer/${offerId}`, { action });
    },
    onMutate: () => {
      setRespondError(null);
    },
    onSuccess: () => {
      setRespondError(null);
    },
    onError: (err: unknown) => {
      setRespondError(extractErrorMessage(err, "Could not update counter-offer response"));
    },
    onSettled: () => {
      invalidateAll();
    },
  });

  const activeScopeEntries = buildScopeRows(listedRates?.rental_term_sheet);

  const listedRows = [
    { label: "Hourly", value: listedRates?.rental_price_hourly },
    { label: "Daily", value: listedRates?.rental_price_daily },
    { label: "Weekly", value: listedRates?.rental_price_weekly },
    { label: "Monthly", value: listedRates?.rental_price_monthly },
    { label: "Sale Price", value: listedRates?.purchase_price },
  ].filter((r) => r.value !== null && r.value !== undefined);

  return (
    <div className="rounded-2xl border border-border bg-card p-6 space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <FileSpreadsheet className="h-5 w-5 text-primary" />
          <div>
            <h2 className="text-lg font-semibold">Price Comparative &amp; Negotiation Sheet</h2>
            <p className="text-xs text-muted-foreground">
              Compare listed tariff, scope responsibilities, and submitted counter-offers.
            </p>
          </div>
        </div>

        <button
          type="button"
          onClick={() => setShowForm((v) => !v)}
          className="rounded-xl bg-primary px-3.5 py-2 text-xs font-semibold text-primary-foreground hover:opacity-90 transition-opacity"
        >
          {showForm ? "Close Counter-Offer Form" : "Send Counter-Offer"}
        </button>
      </div>

      {/* Listed Rate & Scope Snapshot */}
      <div className="grid gap-4 sm:grid-cols-2">
        <div className="rounded-xl border border-border bg-muted/30 p-4 space-y-2">
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
              Listed Pricing
            </span>
            {listedRates?.is_negotiable && (
              <span className="rounded-full bg-emerald-500/15 px-2 py-0.5 text-[10px] font-semibold text-emerald-700 dark:text-emerald-300">
                Negotiable
              </span>
            )}
          </div>
          {listedRows.length > 0 ? (
            <div className="grid grid-cols-2 gap-2 text-sm">
              {listedRows.map((item) => (
                <div key={item.label} className="rounded-lg bg-background/80 px-3 py-2 border border-border/60">
                  <div className="text-[11px] text-muted-foreground">{item.label}</div>
                  <div className="font-semibold">{formatCurrency(item.value)}</div>
                </div>
              ))}
            </div>
          ) : (
            <p className="text-xs text-muted-foreground">
              {listedRates?.contact_for_price ? "Quote on request (no fixed tariff listed)" : "No listed tariff available"}
            </p>
          )}
        </div>

        <div className="rounded-xl border border-border bg-muted/30 p-4 space-y-2">
          <span className="text-xs font-semibold uppercase tracking-wide text-muted-foreground block">
            Listed Scope &amp; Commercial Terms
          </span>
          {activeScopeEntries.length > 0 ? (
            <div className="grid grid-cols-1 gap-1.5 text-xs">
              {activeScopeEntries.map(([label, val]) => (
                <div key={label} className="flex justify-between gap-2 border-b border-border/40 pb-1 last:border-b-0 last:pb-0">
                  <span className="text-muted-foreground">{label}</span>
                  <span className="font-medium text-right">{val}</span>
                </div>
              ))}
            </div>
          ) : (
            <p className="text-xs text-muted-foreground">Standard vendor terms apply unless agreed below.</p>
          )}
        </div>
      </div>

      {/* Counter-Offer Form */}
      {showForm && (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            setFormError(null);
            createOfferMutation.mutate();
          }}
          className="rounded-xl border border-primary/30 bg-primary/5 p-4 space-y-3"
        >
          <div className="grid gap-3 sm:grid-cols-4">
            <div>
              <label className="text-xs font-medium block mb-1">Proposed Rate (INR) *</label>
              <input
                type="number"
                min={1}
                step="any"
                required
                value={proposedRate}
                onChange={(e) => setProposedRate(e.target.value)}
                placeholder="e.g. 145000"
                className="w-full rounded-lg border border-input bg-background px-3 py-2 text-sm outline-none focus:ring-2 focus:ring-ring"
              />
            </div>
            <div>
              <label className="text-xs font-medium block mb-1">Basis *</label>
              <select
                value={rateUnit}
                onChange={(e) => setRateUnit(e.target.value as typeof rateUnit)}
                className="w-full rounded-lg border border-input bg-background px-3 py-2 text-sm outline-none focus:ring-2 focus:ring-ring"
              >
                <option value="hourly">Hourly</option>
                <option value="daily">Daily</option>
                <option value="weekly">Weekly</option>
                <option value="monthly">Monthly</option>
                <option value="sale">Sale Price</option>
              </select>
            </div>
            <div>
              <label className="text-xs font-medium block mb-1">Duration (Optional)</label>
              <input
                type="number"
                min={1}
                value={durationValue}
                onChange={(e) => setDurationValue(e.target.value)}
                placeholder="e.g. 3"
                className="w-full rounded-lg border border-input bg-background px-3 py-2 text-sm outline-none focus:ring-2 focus:ring-ring"
              />
            </div>
            <div>
              <label className="text-xs font-medium block mb-1">Unit</label>
              <select
                value={durationUnit}
                onChange={(e) => setDurationUnit(e.target.value)}
                className="w-full rounded-lg border border-input bg-background px-3 py-2 text-sm outline-none focus:ring-2 focus:ring-ring"
              >
                <option value="hours">Hours</option>
                <option value="days">Days</option>
                <option value="weeks">Weeks</option>
                <option value="months">Months</option>
              </select>
            </div>
          </div>

          <div>
            <label className="text-xs font-medium block mb-1">Scope / Commercial Conditions (Optional)</label>
            <input
              type="text"
              maxLength={500}
              value={termsNote}
              onChange={(e) => setTermsNote(e.target.value)}
              placeholder="e.g. Excluding diesel, operator included, 30-day credit"
              className="w-full rounded-lg border border-input bg-background px-3 py-2 text-sm outline-none focus:ring-2 focus:ring-ring"
            />
          </div>

          {formError && <p className="text-xs text-destructive">{formError}</p>}

          <div className="flex justify-end gap-2">
            <button
              type="button"
              onClick={() => setShowForm(false)}
              className="rounded-lg border border-border px-3 py-1.5 text-xs font-medium hover:bg-muted"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={createOfferMutation.isPending}
              className="inline-flex items-center gap-1.5 rounded-lg bg-primary px-4 py-1.5 text-xs font-semibold text-primary-foreground hover:opacity-90 disabled:opacity-50"
            >
              {createOfferMutation.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Send className="h-3.5 w-3.5" />}
              Submit Counter-Offer
            </button>
          </div>
        </form>
      )}

      {respondError && <p className="text-xs text-destructive">{respondError}</p>}

      {/* Comparative Offers Table */}
      {offers.length > 0 ? (
        <div className="overflow-x-auto rounded-xl border border-border">
          <table className="w-full text-left text-xs">
            <thead className="bg-muted/60 text-muted-foreground uppercase text-[11px]">
              <tr>
                <th className="px-3 py-2.5">Proposed By</th>
                <th className="px-3 py-2.5">Counter Rate</th>
                <th className="px-3 py-2.5">Listed Rate</th>
                <th className="px-3 py-2.5">Variance</th>
                <th className="px-3 py-2.5">Duration &amp; Scope Notes</th>
                <th className="px-3 py-2.5">Status</th>
                <th className="px-3 py-2.5 text-right">Action</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              {offers.map((offer) => {
                const baseRate = getListedRateForUnit(listedRates, offer.rate_unit);
                const variancePct =
                  baseRate && baseRate > 0
                    ? Math.round(((offer.proposed_rate - baseRate) / baseRate) * 100)
                    : null;
                const canRespond =
                  offer.status === "pending" && offer.sender_role !== currentUserRole;

                return (
                  <tr key={offer.id} className="bg-card">
                    <td className="px-3 py-2.5 font-medium capitalize">
                      <div>{offer.sender_role === "vendor" ? "Vendor" : "Customer"}</div>
                      <div className="text-[10px] text-muted-foreground">{formatDate(offer.created_at)}</div>
                    </td>
                    <td className="px-3 py-2.5 font-semibold">
                      {formatCurrency(offer.proposed_rate)}
                      <span className="text-muted-foreground font-normal">
                        {" "}
                        / {RATE_UNIT_LABELS[offer.rate_unit] || offer.rate_unit}
                      </span>
                    </td>
                    <td className="px-3 py-2.5 text-muted-foreground">
                      {formatCurrency(baseRate)}
                    </td>
                    <td className="px-3 py-2.5">
                      {variancePct !== null ? (
                        <span
                          className={
                            variancePct < 0
                              ? "text-emerald-600 font-medium"
                              : variancePct > 0
                                ? "text-amber-600 font-medium"
                                : "text-muted-foreground"
                          }
                        >
                          {variancePct > 0 ? `+${variancePct}%` : `${variancePct}%`}
                        </span>
                      ) : (
                        "—"
                      )}
                    </td>
                    <td className="px-3 py-2.5 max-w-[240px]">
                      {offer.duration_value ? (
                        <div className="font-medium">
                          {offer.duration_value} {offer.duration_unit || ""}
                        </div>
                      ) : null}
                      <div className="text-muted-foreground break-words">
                        {offer.terms_note || "Standard terms"}
                      </div>
                    </td>
                    <td className="px-3 py-2.5">
                      <span
                        className={`inline-flex rounded-full px-2 py-0.5 text-[10px] font-semibold capitalize ${
                          offer.status === "accepted"
                            ? "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300"
                            : offer.status === "rejected"
                              ? "bg-destructive/15 text-destructive"
                              : offer.status === "superseded"
                                ? "bg-muted text-muted-foreground"
                                : "bg-amber-500/15 text-amber-700 dark:text-amber-300"
                        }`}
                      >
                        {offer.status}
                      </span>
                    </td>
                    <td className="px-3 py-2.5 text-right">
                      {canRespond ? (
                        <div className="inline-flex items-center gap-1.5">
                          <button
                            type="button"
                            disabled={respondMutation.isPending}
                            onClick={() =>
                              respondMutation.mutate({ offerId: offer.id, action: "accept" })
                            }
                            className="inline-flex items-center gap-1 rounded-md bg-emerald-600 px-2 py-1 text-[11px] font-medium text-white hover:bg-emerald-700 disabled:opacity-50"
                          >
                            <Check className="h-3 w-3" /> Accept
                          </button>
                          <button
                            type="button"
                            disabled={respondMutation.isPending}
                            onClick={() =>
                              respondMutation.mutate({ offerId: offer.id, action: "reject" })
                            }
                            className="inline-flex items-center gap-1 rounded-md border border-destructive/40 px-2 py-1 text-[11px] font-medium text-destructive hover:bg-destructive/10 disabled:opacity-50"
                          >
                            <X className="h-3 w-3" /> Reject
                          </button>
                        </div>
                      ) : (
                        <span className="text-[11px] text-muted-foreground">—</span>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="text-xs text-muted-foreground border border-dashed border-border rounded-xl p-4 text-center">
          No counter-offers submitted yet. Use &ldquo;Send Counter-Offer&rdquo; to propose revised commercial rates or scope terms.
        </p>
      )}
    </div>
  );
}
