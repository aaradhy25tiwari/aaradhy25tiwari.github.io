"use client";

import { useState, useEffect, useRef } from "react";
import { useSearchParams } from "next/navigation";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { Loader2, Plus, Eye, Pencil, Pause, Play, Trash2, Search, X, RotateCw, Clock, CheckCircle, AlertTriangle, Upload, FileText, ExternalLink, Users, ShieldCheck, ShieldAlert } from "lucide-react";
import apiClient from "@/lib/api/client";
import { useAuth } from "@/hooks/useAuth";
import { formatINR, formatRelativeTime, cn, scrollToTop } from "@/lib/utils";
import type { MachineListItem } from "@/types/machine";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";

const statusStyles: Record<string, string> = {
  approved: "badge-status-approved",
  pending: "badge-status-pending",
  rejected: "badge-status-rejected",
  paused: "badge-status-paused",
};

export function VendorListingsPage() {
  const { user } = useAuth();
  const queryClient = useQueryClient();
  const searchParams = useSearchParams();
  const urlStatus = searchParams.get("status");
  const [statusFilter, setStatusFilter] = useState<string | null>(urlStatus || null);
  const [page, setPage] = useState(1);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);
  const [docsTarget, setDocsTarget] = useState<MachineListItem | null>(null);
  const [docsList, setDocsList] = useState<Array<{ id: string; doc_type: string; original_filename?: string; url?: string; created_at?: string }>>([]);
  const [docsLoading, setDocsLoading] = useState(false);
  const [docsFetchError, setDocsFetchError] = useState<string | null>(null);
  const [uploadingDoc, setUploadingDoc] = useState(false);
  const [docError, setDocError] = useState<string | null>(null);
  const docsGenRef = useRef(0);

  const fetchDocsForModal = async (machineId: string, gen: number) => {
    setDocsLoading(true);
    setDocsFetchError(null);
    try {
      const { data } = await apiClient.get<{ documents: typeof docsList }>(`/vendor/listings/${machineId}/documents`);
      if (docsGenRef.current !== gen) return;
      const fetched = data.documents || [];
      setDocsList((prev) => {
        const fetchedIds = new Set(fetched.map((d) => d.id));
        const extraUploaded = prev.filter((d) => !fetchedIds.has(d.id));
        return [...extraUploaded, ...fetched];
      });
    } catch (err: any) {
      if (docsGenRef.current !== gen) return;
      setDocsFetchError(err?.response?.data?.detail || err?.message || "Failed to load ownership documents.");
    } finally {
      if (docsGenRef.current === gen) {
        setDocsLoading(false);
      }
    }
  };

  const openDocsModal = async (machine: MachineListItem) => {
    docsGenRef.current += 1;
    const gen = docsGenRef.current;
    setDocsTarget(machine);
    setDocsList([]);
    setDocError(null);
    setDocsFetchError(null);
    await fetchDocsForModal(machine.id, gen);
  };

  const closeDocsModal = () => {
    docsGenRef.current += 1;
    setDocsTarget(null);
    setDocsList([]);
    setDocsLoading(false);
    setDocsFetchError(null);
    setDocError(null);
    setUploadingDoc(false);
  };

  const handleUploadOwnershipDoc = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file || !docsTarget) return;
    const targetId = docsTarget.id;
    const gen = docsGenRef.current;
    setUploadingDoc(true);
    setDocError(null);
    try {
      const fd = new FormData();
      fd.append("file", file);
      fd.append("doc_type", "ownership");
      const { data } = await apiClient.post(`/vendor/listings/${targetId}/documents`, fd);
      if (docsGenRef.current !== gen) return;
      setDocsList((prev) => [data, ...prev.filter((d) => d.id !== data.id)]);
    } catch (err: any) {
      if (docsGenRef.current !== gen) return;
      setDocError(err?.response?.data?.detail || err?.message || "Failed to upload document.");
    } finally {
      if (docsGenRef.current === gen) {
        setUploadingDoc(false);
      }
      e.target.value = "";
    }
  };

  useEffect(() => {
    setStatusFilter(urlStatus || null);
    setPage(1);
  }, [urlStatus]);

  const { data, isLoading, error } = useQuery<{ results: MachineListItem[]; total: number; total_pages: number }>({
    queryKey: ["vendor-listings", statusFilter, page],
    queryFn: async () => {
      const params = new URLSearchParams({ page: String(page), per_page: "10" });
      if (statusFilter) params.set("status_filter", statusFilter);
      const { data } = await apiClient.get(`/vendor/listings?${params}`);
      return data;
    },
  });

  const toggleMutation = useMutation({
    mutationFn: async (listingId: string) => {
      await apiClient.patch(`/vendor/listings/${listingId}/toggle`);
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["vendor-listings"] });
    },
  });

  const reactivateMutation = useMutation({
    mutationFn: async (listingId: string) => {
      const { data } = await apiClient.post(`/vendor/listings/${listingId}/reactivate`);
      return data;
    },
    onSuccess: (res) => {
      queryClient.invalidateQueries({ queryKey: ["vendor-listings"] });
      setSuccessMsg(res.message || "Listing reactivated successfully!");
      setTimeout(() => setSuccessMsg(null), 4000);
    },
  });

  const deleteMutation = useMutation({
    mutationFn: async (listingId: string) => {
      await apiClient.delete(`/vendor/listings/${listingId}`);
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["vendor-listings"] });
    },
  });

  const { data: companyTeam } = useQuery<{
    has_company: boolean;
    is_primary: boolean;
    company_approved: boolean;
    company?: { id: string; name: string; gstin?: string | null; pan?: string | null } | null;
    members: Array<{
      id: string;
      full_name: string;
      email: string;
      phone?: string | null;
      role: string;
      is_company_primary: boolean;
      company_approved: boolean;
      created_at?: string | null;
    }>;
  }>({
    queryKey: ["vendor-company-users"],
    queryFn: async () => {
      const { data } = await apiClient.get("/vendor/company-users");
      return data;
    },
  });

  const companyMemberAction = useMutation({
    mutationFn: async ({ memberId, action }: { memberId: string; action: "approve" | "revoke" }) => {
      const { data } = await apiClient.post(`/vendor/company-users/${memberId}/${action}`);
      return data;
    },
    onSuccess: (res) => {
      queryClient.invalidateQueries({ queryKey: ["vendor-company-users"] });
      setSuccessMsg(res.message || "Updated team member permissions.");
      setTimeout(() => setSuccessMsg(null), 4000);
    },
  });

  const isPendingCompanyApproval =
    Boolean(user?.company_id) && user?.is_company_primary === false && user?.company_approved === false;

  const filters = [
    { label: "All", value: null },
    { label: "Approved", value: "approved" },
    { label: "Pending", value: "pending" },
    { label: "Inactive / Expired", value: "inactive" },
    { label: "Paused", value: "paused" },
    { label: "Rejected", value: "rejected" },
  ];

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-semibold">My Listings</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            {data ? `${data.total} listing${data.total !== 1 ? "s" : ""}` : "Manage your equipment"}
          </p>
        </div>
        {isPendingCompanyApproval ? (
          <span
            title="Primary User approval required before posting listings"
            className="inline-flex items-center gap-2 rounded-xl bg-muted px-4 py-2.5 text-sm font-semibold text-muted-foreground cursor-not-allowed opacity-70"
          >
            <Plus className="h-4 w-4" />
            Add Machine
          </span>
        ) : (
          <Link
            href="/dashboard/vendor/listings/new"
            className="inline-flex items-center gap-2 rounded-xl bg-primary px-4 py-2.5 text-sm font-semibold text-primary-foreground transition hover:bg-primary/90"
          >
            <Plus className="h-4 w-4" />
            Add Machine
          </Link>
        )}
      </div>

      {isPendingCompanyApproval && (
        <div className="flex items-start gap-3 rounded-2xl border border-amber-500/30 bg-amber-500/10 p-4 text-sm text-amber-800 dark:text-amber-300">
          <ShieldAlert className="h-5 w-5 shrink-0 mt-0.5" />
          <div>
            <p className="font-semibold">Pending Approval from Company Primary User</p>
            <p className="text-xs mt-1 opacity-90">
              You were added as an Additional User under your company&apos;s GSTIN/PAN. Your Primary User must approve your account before you can post or edit equipment listings on behalf of the company.
            </p>
          </div>
        </div>
      )}

      {companyTeam?.has_company && companyTeam.is_primary && companyTeam.members.length > 1 && (
        <div className="rounded-2xl border border-border bg-card p-5 space-y-3">
          <div className="flex items-center justify-between gap-2 flex-wrap">
            <div className="flex items-center gap-2">
              <Users className="h-4 w-4 text-primary" />
              <h2 className="text-sm font-semibold">
                Company Team Permissions ({companyTeam.company?.name || "Company"})
              </h2>
            </div>
            {companyTeam.company?.gstin && (
              <span className="font-mono text-[11px] text-muted-foreground bg-muted px-2 py-0.5 rounded">
                GSTIN: {companyTeam.company.gstin}
              </span>
            )}
          </div>
          <div className="divide-y divide-border rounded-xl border border-border overflow-hidden">
            {companyTeam.members
              .filter((m) => !m.is_company_primary)
              .map((member) => (
                <div key={member.id} className="flex items-center justify-between gap-3 bg-background px-4 py-3 text-xs flex-wrap">
                  <div>
                    <div className="font-semibold flex items-center gap-2">
                      <span>{member.full_name}</span>
                      {member.company_approved ? (
                        <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/15 px-2 py-0.5 text-[10px] font-semibold text-emerald-700 dark:text-emerald-300">
                          <ShieldCheck className="h-3 w-3" /> Approved
                        </span>
                      ) : (
                        <span className="inline-flex items-center gap-1 rounded-full bg-amber-500/15 px-2 py-0.5 text-[10px] font-semibold text-amber-700 dark:text-amber-300">
                          <Clock className="h-3 w-3" /> Awaiting Your Approval
                        </span>
                      )}
                    </div>
                    <p className="text-muted-foreground mt-0.5">
                      {member.email}{member.phone ? ` · ${member.phone}` : ""}
                    </p>
                  </div>
                  <div>
                    {member.company_approved ? (
                      <button
                        type="button"
                        disabled={companyMemberAction.isPending}
                        onClick={() => companyMemberAction.mutate({ memberId: member.id, action: "revoke" })}
                        className="rounded-lg border border-destructive/40 px-3 py-1.5 text-[11px] font-medium text-destructive hover:bg-destructive/10 disabled:opacity-50 cursor-pointer"
                      >
                        Revoke Access
                      </button>
                    ) : (
                      <button
                        type="button"
                        disabled={companyMemberAction.isPending}
                        onClick={() => companyMemberAction.mutate({ memberId: member.id, action: "approve" })}
                        className="rounded-lg bg-emerald-600 px-3 py-1.5 text-[11px] font-semibold text-white hover:bg-emerald-700 disabled:opacity-50 cursor-pointer"
                      >
                        Approve User
                      </button>
                    )}
                  </div>
                </div>
              ))}
          </div>
        </div>
      )}

      {successMsg && (
        <div className="flex items-center gap-2 rounded-xl border border-emerald-500/20 bg-emerald-500/10 p-3 text-sm font-medium text-emerald-600 animate-in fade-in duration-200">
          <CheckCircle className="h-4 w-4 shrink-0" />
          <span>{successMsg}</span>
        </div>
      )}

      <div className="flex flex-wrap gap-2">
        {filters.map((f) => (
          <button
            key={f.label}
            onClick={() => { setStatusFilter(f.value); setPage(1); }}
            className={cn(
              "filter-pill transition cursor-pointer",
              statusFilter === f.value && "border-primary bg-primary/10 text-primary font-semibold",
            )}
          >
            {f.label}
            {statusFilter === f.value && <X className="h-3 w-3" />}
          </button>
        ))}
      </div>

      {isLoading ? (
        <div className="flex items-center justify-center py-16 text-muted-foreground">
          <Loader2 className="h-6 w-6 animate-spin" />
        </div>
      ) : error ? (
        <div className="rounded-xl border border-destructive/30 bg-destructive/10 p-6 text-center text-destructive">
          Failed to load listings.
        </div>
      ) : !data?.results.length ? (
        <div className="rounded-2xl border border-dashed border-border/60 p-12 text-center">
          <Search className="mx-auto h-8 w-8 text-muted-foreground" />
          <p className="mt-4 font-medium">No listings found</p>
          <p className="mt-1 text-sm text-muted-foreground">
            {statusFilter ? "Try a different filter." : "Add your first machine to get started."}
          </p>
        </div>
      ) : (
        <div className="space-y-3">
          {data.results.map((machine) => {
            const isInactive = !machine.availability || machine.status === "paused" || machine.is_expired;

            return (
              <div
                key={machine.id}
                className={cn(
                  "group relative flex flex-col sm:flex-row sm:items-center justify-between gap-4 rounded-2xl border border-border bg-card p-4 transition hover:border-primary/40 hover:bg-card/90",
                  isInactive && "border-amber-500/30 bg-card/70"
                )}
              >
                <Link
                  href={`/machines/${machine.slug}?from=vendor`}
                  className="flex flex-1 items-start sm:items-center gap-4 min-w-0"
                >
                  <div className="h-16 w-16 shrink-0 overflow-hidden rounded-xl bg-muted">
                    {machine.primary_image?.display_url ? (
                      <img src={machine.primary_image.display_url} alt={machine.title} className="h-full w-full object-cover group-hover:scale-105 transition-transform duration-300" />
                    ) : (
                      <div className="flex h-full items-center justify-center text-xs text-muted-foreground">No img</div>
                    )}
                  </div>
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="truncate font-semibold group-hover:text-primary transition-colors">{machine.title}</span>
                      
                      {machine.is_expired ? (
                        <span className="rounded-full bg-rose-500/10 text-rose-500 border border-rose-500/20 px-2.5 py-0.5 text-[10px] font-bold uppercase tracking-wider">
                          Expired
                        </span>
                      ) : !machine.availability && machine.status === "approved" ? (
                        <span className="rounded-full bg-amber-500/10 text-amber-500 border border-amber-500/20 px-2.5 py-0.5 text-[10px] font-bold uppercase tracking-wider">
                          Unavailable
                        </span>
                      ) : (
                        <span className={cn("rounded-full px-2.5 py-0.5 text-[10px] font-medium uppercase tracking-wider", statusStyles[machine.status])}>
                          {machine.status}
                        </span>
                      )}
                    </div>
                    <p className="text-xs text-muted-foreground mt-0.5">
                      {machine.make} &middot; {machine.model} &middot; {machine.city}, {machine.state}
                    </p>
                    <div className="mt-1 flex flex-wrap items-center gap-3 text-xs text-muted-foreground">
                      <span>{machine.views_count} views</span>
                      <span>{machine.enquiries_count} enquiries</span>
                      {machine.rental_price_daily ? (
                        <span className="font-semibold text-foreground">{formatINR(machine.rental_price_daily)}/day</span>
                      ) : machine.rental_price_hourly ? (
                        <span className="font-semibold text-foreground">{formatINR(machine.rental_price_hourly)}/hr</span>
                      ) : machine.rental_price_monthly ? (
                        <span className="font-semibold text-foreground">{formatINR(machine.rental_price_monthly)}/mo</span>
                      ) : machine.rental_price_weekly ? (
                        <span className="font-semibold text-foreground">{formatINR(machine.rental_price_weekly)}/wk</span>
                      ) : machine.purchase_price ? (
                        <span className="font-semibold text-foreground">{formatINR(machine.purchase_price)}</span>
                      ) : machine.contact_for_price ? (
                        <span className="font-medium text-muted-foreground">Price on Request</span>
                      ) : null}

                      {machine.is_negotiable && !machine.contact_for_price && (
                        <span className="text-[11px] font-medium text-emerald-600 bg-emerald-500/10 dark:text-emerald-400 border border-emerald-500/20 px-1.5 py-0.5 rounded">
                          Negotiable
                        </span>
                      )}

                      {machine.expires_at && (
                        <span className={cn("flex items-center gap-1 text-[11px]", machine.is_expired ? "text-rose-500 font-semibold" : "text-muted-foreground")}>
                          <Clock className="h-3 w-3" />
                          {machine.is_expired
                            ? `Expired ${formatRelativeTime(machine.expires_at)}`
                            : `Valid until ${new Date(machine.expires_at).toLocaleDateString()}`}
                        </span>
                      )}

                      {machine.is_duplicate_flag && (
                        <span className="inline-flex items-center gap-1 rounded bg-amber-500/15 border border-amber-500/30 px-2 py-0.5 text-[10px] font-semibold text-amber-600 dark:text-amber-400">
                          <AlertTriangle className="h-3 w-3" /> Duplicate Check
                        </span>
                      )}
                      {machine.ownership_docs_requested && (
                        <span className="inline-flex items-center gap-1 rounded bg-destructive/15 border border-destructive/30 px-2 py-0.5 text-[10px] font-semibold text-destructive">
                          <FileText className="h-3 w-3" /> Ownership Proof Requested
                        </span>
                      )}
                    </div>
                  </div>
                </Link>
                
                <div className="flex shrink-0 items-center gap-1.5 z-10 justify-end flex-wrap">
                  {(machine.ownership_docs_requested || machine.is_duplicate_flag) && (
                    <button
                      type="button"
                      onClick={() => openDocsModal(machine)}
                      className="flex items-center gap-1.5 rounded-xl border border-amber-500/40 bg-amber-500/10 px-3 py-1.5 text-xs font-semibold text-amber-600 dark:text-amber-400 hover:bg-amber-500/20 transition cursor-pointer"
                      title="Upload RC, Purchase Invoice, or Owner Authorization"
                    >
                      <Upload className="h-3.5 w-3.5" />
                      Ownership Docs
                    </button>
                  )}
                  {/* Reactivate Button for inactive, unavailable, paused, or expired listings */}
                  {isInactive && (
                    <button
                      onClick={() => reactivateMutation.mutate(machine.id)}
                      disabled={reactivateMutation.isPending}
                      className="flex items-center gap-1.5 rounded-xl bg-emerald-500 text-white px-3 py-1.5 text-xs font-semibold hover:bg-emerald-600 transition shadow-sm cursor-pointer disabled:opacity-50"
                      title="Reactivate this machine listing"
                    >
                      {reactivateMutation.isPending ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <RotateCw className="h-3.5 w-3.5" />
                      )}
                      Reactivate
                    </button>
                  )}

                  <Link
                    href={`/dashboard/vendor/listings/${machine.id}/edit`}
                    className="rounded-lg p-2 text-muted-foreground transition hover:bg-muted hover:text-foreground"
                    aria-label="Edit listing"
                    title="Edit listing"
                  >
                    <Pencil className="h-4 w-4" />
                  </Link>

                  {(machine.status === "approved" || machine.status === "paused") && (
                    <button
                      onClick={() => toggleMutation.mutate(machine.id)}
                      className="rounded-lg p-2 text-muted-foreground transition hover:bg-muted hover:text-foreground cursor-pointer"
                      aria-label={isInactive ? "Activate listing" : "Pause listing"}
                      title={isInactive ? "Activate listing" : "Pause listing"}
                    >
                      {isInactive ? <Play className="h-4 w-4" /> : <Pause className="h-4 w-4" />}
                    </button>
                  )}

                  <button
                    onClick={() => { if (confirm("Delete this listing?")) deleteMutation.mutate(machine.id); }}
                    className="rounded-lg p-2 text-muted-foreground transition hover:bg-destructive/10 hover:text-destructive cursor-pointer"
                    aria-label="Delete listing"
                    title="Delete listing"
                  >
                    <Trash2 className="h-4 w-4" />
                  </button>
                  <Link
                    href={`/machines/${machine.slug}?from=vendor`}
                    className="rounded-lg p-2 text-muted-foreground transition hover:bg-muted hover:text-foreground"
                    aria-label="View listing preview"
                    title="View listing preview"
                  >
                    <Eye className="h-4 w-4" />
                  </Link>
                </div>
              </div>
            );
          })}

          {data.total_pages > 1 && (
            <div className="flex items-center justify-center gap-2 pt-4">
              {Array.from({ length: data.total_pages }, (_, i) => i + 1).map((p) => (
                <button
                  key={p}
                  onClick={() => {
                    setPage(p);
                    scrollToTop();
                  }}
                  className={cn(
                    "flex h-8 w-8 items-center justify-center rounded-lg text-sm transition cursor-pointer",
                    page === p ? "bg-primary text-primary-foreground" : "bg-muted text-muted-foreground hover:bg-muted/80",
                  )}
                >
                  {p}
                </button>
              ))}
            </div>
          )}
        </div>
      )}

      {/* Ownership Document Upload Modal */}
      <Dialog open={!!docsTarget} onOpenChange={(o) => !o && closeDocsModal()}>
        <DialogContent className="max-w-md">
          {docsTarget && (
            <>
              <DialogHeader>
                <DialogTitle>Ownership Verification Documents</DialogTitle>
                <DialogDescription>
                  Upload RC Book, purchase invoice, or written owner authorization for <strong>{docsTarget.title}</strong>. Visible only to Platform Admins.
                </DialogDescription>
              </DialogHeader>

              {docsTarget.ownership_docs_note && (
                <div className="rounded-xl border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-amber-700 dark:text-amber-300">
                  <strong>Admin Request:</strong> {docsTarget.ownership_docs_note}
                </div>
              )}

              <div className="space-y-3 my-2">
                <label className={cn(
                  "flex flex-col items-center justify-center rounded-xl border-2 border-dashed border-border bg-muted/20 p-5 text-center transition",
                  (uploadingDoc || docsLoading) ? "opacity-50 cursor-not-allowed" : "cursor-pointer hover:border-primary/40"
                )}>
                  {uploadingDoc ? (
                    <Loader2 className="h-5 w-5 animate-spin text-primary" />
                  ) : (
                    <Upload className="h-5 w-5 text-primary mb-1" />
                  )}
                  <span className="text-xs font-semibold">
                    {docsLoading ? "Loading documents..." : uploadingDoc ? "Uploading..." : "Click to upload PDF, JPG, PNG or WebP"}
                  </span>
                  <input
                    type="file"
                    accept="application/pdf,image/jpeg,image/png,image/webp"
                    className="hidden"
                    disabled={uploadingDoc || docsLoading}
                    onChange={handleUploadOwnershipDoc}
                  />
                </label>

                {docError && <p className="text-xs text-destructive">{docError}</p>}

                <div className="space-y-2 max-h-48 overflow-y-auto">
                  {docsLoading ? (
                    <div className="flex justify-center py-4"><Loader2 className="h-4 w-4 animate-spin" /></div>
                  ) : docsFetchError ? (
                    <div className="rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-center space-y-2">
                      <p className="text-xs text-destructive">{docsFetchError}</p>
                      <button
                        type="button"
                        onClick={() => fetchDocsForModal(docsTarget.id, docsGenRef.current)}
                        className="rounded-md border border-border bg-background px-2.5 py-1 text-[11px] font-semibold hover:bg-muted cursor-pointer"
                      >
                        Retry
                      </button>
                    </div>
                  ) : docsList.length === 0 ? (
                    <p className="text-xs text-muted-foreground text-center py-2">No ownership documents uploaded yet.</p>
                  ) : (
                    docsList.map((doc) => (
                      <div key={doc.id} className="flex items-center justify-between rounded-lg border border-border bg-background px-3 py-2 text-xs">
                        <span className="truncate font-medium">{doc.original_filename || doc.doc_type}</span>
                        {doc.url && (
                          <a href={doc.url} target="_blank" rel="noopener noreferrer" className="text-primary hover:underline flex items-center gap-1 shrink-0 ml-2">
                            View <ExternalLink className="h-3 w-3" />
                          </a>
                        )}
                      </div>
                    ))
                  )}
                </div>
              </div>

              <DialogFooter>
                <button
                  type="button"
                  onClick={closeDocsModal}
                  className="rounded-xl border border-border px-4 py-2 text-xs font-semibold hover:bg-muted cursor-pointer"
                >
                  Close
                </button>
              </DialogFooter>
            </>
          )}
        </DialogContent>
      </Dialog>
    </div>
  );
}
