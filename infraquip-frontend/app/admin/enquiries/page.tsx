"use client";

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { Loader2, MessageSquare, AlertTriangle, RefreshCw, ChevronLeft, ChevronRight } from "lucide-react";
import apiClient from "@/lib/api/client";
import { formatRelativeTime, cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";

const PAGE_SIZE = 50;

interface AdminEnquiryItem {
  id: string;
  enquiry_number?: string | null;
  requirement_type?: string | null;
  machine_title?: string | null;
  customer_name?: string | null;
  vendor_name?: string | null;
  status: string;
  location_of_use?: string | null;
  created_at?: string | null;
}

export default function AdminEnquiriesPage() {
  const [page, setPage] = useState(1);

  const { data, isLoading, isFetching, isError, refetch } = useQuery<AdminEnquiryItem[]>({
    queryKey: ["admin-enquiries", page],
    queryFn: async () => {
      const { data } = await apiClient.get<AdminEnquiryItem[]>("/admin/enquiries", {
        params: { page, per_page: PAGE_SIZE },
      });
      return Array.isArray(data) ? data : [];
    },
  });

  const items = data ?? [];
  const hasNextPage = items.length === PAGE_SIZE;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold">Enquiries</h1>
        <p className="mt-1 text-sm text-muted-foreground">Monitor all platform enquiries.</p>
      </div>
      {isLoading ? (
        <div className="flex justify-center py-16"><Loader2 className="h-6 w-6 animate-spin" /></div>
      ) : isError ? (
        <div className="rounded-2xl border border-destructive/30 bg-destructive/10 p-8 text-center space-y-3">
          <AlertTriangle className="mx-auto h-7 w-7 text-destructive" />
          <p className="font-medium text-destructive">Failed to load enquiries</p>
          <Button variant="outline" size="sm" onClick={() => refetch()}>
            <RefreshCw className="mr-2 h-3.5 w-3.5" />
            Retry
          </Button>
        </div>
      ) : items.length === 0 ? (
        <div className="rounded-2xl border border-dashed p-12 text-center space-y-3">
          <MessageSquare className="mx-auto h-8 w-8 text-muted-foreground" />
          <p className="font-medium">
            {page > 1 ? "No more enquiries on this page" : "No enquiries yet"}
          </p>
          {page > 1 && (
            <Button variant="outline" size="sm" onClick={() => setPage((p) => Math.max(1, p - 1))}>
              <ChevronLeft className="mr-1 h-3.5 w-3.5" />
              Previous Page
            </Button>
          )}
        </div>
      ) : (
        <div className="space-y-4">
          <div className="space-y-2">
            {items.map((e) => (
              <Link
                key={e.id}
                href={`/admin/enquiries/${e.id}`}
                className="flex items-center justify-between gap-3 rounded-2xl border border-border bg-card p-4 transition hover:border-primary/30"
              >
                <div className="min-w-0 flex-1 space-y-0.5">
                  <div className="flex items-center gap-2">
                    <p className="truncate font-medium">
                      {e.machine_title || "General Equipment Procurement"}
                    </p>
                    {e.enquiry_number && (
                      <span className="shrink-0 rounded bg-muted px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground">
                        {e.enquiry_number}
                      </span>
                    )}
                  </div>
                  <p className="truncate text-xs text-muted-foreground">
                    {e.customer_name || "Customer"} &rarr; {e.vendor_name || "Vendor"}
                    {e.location_of_use ? ` · ${e.location_of_use}` : ""}
                  </p>
                  {e.created_at && (
                    <p className="text-[11px] text-muted-foreground/80">
                      {formatRelativeTime(e.created_at)}
                    </p>
                  )}
                </div>
                <span className={cn(
                  "rounded-full px-2.5 py-0.5 text-[10px] font-medium capitalize shrink-0",
                  e.status === "pending" && "bg-amber-500/10 text-amber-500",
                  e.status === "replied" && "bg-blue-500/10 text-blue-500",
                  e.status === "closed" && "bg-muted text-muted-foreground",
                )}>{e.status}</span>
              </Link>
            ))}
          </div>

          {(page > 1 || hasNextPage) && (
            <div className="flex items-center justify-between pt-2">
              <Button
                variant="outline"
                size="sm"
                disabled={page <= 1 || isFetching}
                onClick={() => setPage((p) => Math.max(1, p - 1))}
              >
                <ChevronLeft className="mr-1 h-4 w-4" />
                Previous
              </Button>
              <span className="text-xs text-muted-foreground">Page {page}</span>
              <Button
                variant="outline"
                size="sm"
                disabled={!hasNextPage || isFetching}
                onClick={() => setPage((p) => p + 1)}
              >
                Next
                <ChevronRight className="ml-1 h-4 w-4" />
              </Button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
