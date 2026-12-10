"use client";

import { useEffect, useRef, useState, useCallback, useMemo } from "react";
import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { z } from "zod";
import { useRouter } from "next/navigation";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { 
  Loader2, CheckCircle, ChevronRight, ChevronLeft, Save, CloudOff, 
  LocateFixed, Search, Clock, Calendar, CalendarDays, CalendarRange, Check, Sparkles, ChevronDown,
  ShieldCheck, Upload, FileText, AlertTriangle
} from "lucide-react";
import { TermSheetFormStep } from "./TermSheetFormStep";
import type { RentalTermSheet, SaleTermSheet } from "@/types/machine";
import { 
  DEFAULT_RENTAL_TERMS, 
  DEFAULT_SALE_TERMS, 
  calculateHasCustomTerms 
} from "@/types/machine";

export { DEFAULT_RENTAL_TERMS, DEFAULT_SALE_TERMS, calculateHasCustomTerms };
import apiClient from "@/lib/api/client";
import { useAuth } from "@/hooks/useAuth";
import { Button } from "@/components/ui/button";
import { cn, scrollToTop, sortCategoriesAlphabetical } from "@/lib/utils";
import type { Category, Machine } from "@/types/machine";
import { ImageUploader } from "@/components/shared/ImageUploader";
import { 
  getMakesForCategory, 
  getModelsForMake, 
  getCapacityForModel, 
  type EquipmentMasterItem 
} from "@/lib/data/equipmentMasterData";

const CURRENT_YEAR = new Date().getFullYear();

const schema = z.object({
  title: z.string().min(5, "Title must be at least 5 characters"),
  make: z.string().min(2, "Make / Brand is required"),
  model: z.string().min(1, "Model is required"),
  year_of_manufacture: z
    .number({ message: "Year is required" })
    .min(1980, "Year must be 1980 or later")
    .max(CURRENT_YEAR, `Year cannot be in the future (max ${CURRENT_YEAR})`),
  condition: z.enum(["new", "excellent", "good", "fair"]),
  running_condition: z.enum(["running", "not_running"]),
  hmr: z.number().min(0, "Cannot be negative").optional(),
  ownership_type: z.enum(["owner", "dealer"]),
  category_id: z.string().min(1, "Please select a category"),
  capacity_specs: z.string().min(3, "Capacity details are required"),
  description: z.string().min(10, "Description must be at least 10 characters"),
  listing_type: z.enum(["rent", "sale", "both"]),
  min_rental_duration: z.string().nullish(),
  availability: z.boolean(),
  city: z.string().min(2, "City is required").max(40, "City cannot exceed 40 characters"),
  state: z.string().min(2, "State is required").max(40, "State cannot exceed 40 characters"),
  latitude: z.number().optional(),
  longitude: z.number().optional(),
  rental_price_hourly: z.number().positive("Price must be positive").optional(),
  rental_price_daily: z.number().positive("Price must be positive").optional(),
  rental_price_weekly: z.number().positive("Price must be positive").optional(),
  rental_price_monthly: z.number().positive("Price must be positive").optional(),
  purchase_price: z.number().positive("Price must be positive").optional(),
  contact_for_price: z.boolean(),
  is_negotiable: z.boolean(),
  is_rto_registered: z.boolean().default(true),
  registration_number: z.string().optional(),
  chassis_number: z.string().optional(),
  machine_serial_no: z.string().optional(),
  serial_plate_photo_url: z.string().optional(),
  rental_term_sheet: z.any().optional(),
  sale_term_sheet: z.any().optional(),
  has_custom_terms: z.boolean().optional(),
});

type FormData = z.infer<typeof schema>;

// ── Step config ───────────────────────────────────────────────
const STEPS = [
  { id: "details",  label: "Machine Details" },
  { id: "pricing",  label: "Pricing" },
  { id: "location", label: "Location" },
  { id: "images",   label: "Photos" },
  { id: "terms",    label: "Term Sheet" },
];

// ── Field group ───────────────────────────────────────────────
function Field({
  label, error, children, hint,
}: { label: string; error?: string; children: React.ReactNode; hint?: string }) {
  return (
    <div className="space-y-1.5">
      <label className="text-sm font-medium text-foreground">{label}</label>
      {children}
      {hint && !error && <p className="text-xs text-muted-foreground">{hint}</p>}
      {error && <p className="text-xs text-destructive">{error}</p>}
    </div>
  );
}

function Input({ className, error, ...props }: React.InputHTMLAttributes<HTMLInputElement> & { error?: boolean }) {
  return (
    <input
      className={cn(
        "w-full rounded-xl border bg-background px-4 py-2.5 text-sm outline-none transition-all placeholder:text-muted-foreground/50",
        "focus:ring-2 focus:ring-primary/20 focus:border-primary",
        error ? "border-destructive" : "border-border",
        className
      )}
      {...props}
    />
  );
}

function Select({ className, error, children, ...props }: React.SelectHTMLAttributes<HTMLSelectElement> & { error?: boolean }) {
  return (
    <div className="relative w-full">
      <select
        className={cn(
          "w-full rounded-xl border bg-background px-4 py-2.5 pr-10 text-sm outline-none transition-all appearance-none cursor-pointer",
          "focus:ring-2 focus:ring-primary/20 focus:border-primary",
          error ? "border-destructive" : "border-border",
          className
        )}
        {...props}
      >
        {children}
      </select>
      <div className="pointer-events-none absolute right-3 top-1/2 -translate-y-1/2 text-muted-foreground">
        <ChevronDown className="h-4 w-4" />
      </div>
    </div>
  );
}

// ── Duration parser helper ────────────────────────────────────

function parseDuration(raw?: string | null): { value: number | ""; unit: "hours" | "days" | "weeks" | "months" } {
  if (!raw) return { value: 1, unit: "days" };
  const str = raw.toLowerCase().trim();
  if (str.includes("_")) {
    const [n, u] = str.split("_");
    const num = parseInt(n, 10) || 1;
    let unitStr = u || "day";
    if (!unitStr.endsWith("s")) unitStr = `${unitStr}s`;
    if (["hours", "days", "weeks", "months"].includes(unitStr)) {
      return { value: num, unit: unitStr as "hours" | "days" | "weeks" | "months" };
    }
    return { value: num, unit: "days" };
  }
  const match = str.match(/^(\d+)\s*([a-z]+)$/);
  if (match) {
    const num = parseInt(match[1], 10);
    let unitStr = match[2];
    if (!unitStr.endsWith("s")) unitStr = `${unitStr}s`;
    if (["hours", "days", "weeks", "months"].includes(unitStr)) {
      return { value: num, unit: unitStr as "hours" | "days" | "weeks" | "months" };
    }
  }
  return { value: 1, unit: "days" };
}

// ── Props ─────────────────────────────────────────────────────
interface ListingFormProps {
  /** Existing machine for edit mode — undefined for create */
  machine?: Machine;
}

const EMPTY_FORM_VALUES: Partial<FormData> = {
  title: "",
  make: "",
  model: "",
  year_of_manufacture: undefined,
  condition: undefined,
  running_condition: undefined,
  hmr: undefined,
  ownership_type: undefined,
  category_id: "",
  capacity_specs: "",
  description: "",
  listing_type: "rent",
  min_rental_duration: undefined,
  availability: true,
  city: "",
  state: "",
  rental_price_hourly: undefined,
  rental_price_daily: undefined,
  rental_price_weekly: undefined,
  rental_price_monthly: undefined,
  purchase_price: undefined,
  contact_for_price: false,
  is_negotiable: false,
  is_rto_registered: true,
  registration_number: "",
  chassis_number: "",
  machine_serial_no: "",
  serial_plate_photo_url: "",
};

// ── Component ─────────────────────────────────────────────────
export function ListingForm({ machine }: ListingFormProps) {
  const DRAFT_KEY = "infraquip_listing_draft";
  const { user } = useAuth();
  const router = useRouter();
  const queryClient = useQueryClient();
  const isEditingRoute = !!machine;
  const [categories, setCategories] = useState<Category[]>([]);
  const [step, setStep] = useState(0);
  const [serverError, setServerError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  const [savedId, setSavedId] = useState<string | null>(machine?.id ?? null);
  const isEditing = Boolean(machine?.id || savedId);
  const [saveAction, setSaveAction] = useState<"photos" | "finish">("photos");
  const [draftSaved, setDraftSaved] = useState(false);
  const [availableDraft, setAvailableDraft] = useState<(Partial<FormData> & {
    saved_id?: string | null;
    rental_term_sheet?: RentalTermSheet | null;
    sale_term_sheet?: SaleTermSheet | null;
  }) | null>(null);
  const [feedbackMessage, setFeedbackMessage] = useState<string | null>(null);
  const autosaveTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  // ── RTO & Serial Plate State ──
  const [rtoError, setRtoError] = useState<string | null>(null);
  const [isUploadingPlate, setIsUploadingPlate] = useState(false);
  const [plateUploadError, setPlateUploadError] = useState<string | null>(null);
  const [platePreviewUrl, setPlatePreviewUrl] = useState<string | null>(
    machine?.serial_plate_photo_url && machine.serial_plate_photo_url.startsWith("http")
      ? machine.serial_plate_photo_url
      : null
  );
  const [duplicateWarning, setDuplicateWarning] = useState<string | null>(null);

  // ── Term Sheet State ──
  const [rentalTerms, setRentalTerms] = useState<RentalTermSheet | null>(
    (machine?.rental_term_sheet as RentalTermSheet) || null
  );
  const [saleTerms, setSaleTerms] = useState<SaleTermSheet | null>(
    (machine?.sale_term_sheet as SaleTermSheet) || null
  );
  const [previousListingsTerms, setPreviousListingsTerms] = useState<any[]>([]);
  const [isSavingTerms, setIsSavingTerms] = useState(false);
  const [hasUnsavedRestoredEdits, setHasUnsavedRestoredEdits] = useState(false);
  const savedRentalTermsRef = useRef<RentalTermSheet | null>(
    (machine?.rental_term_sheet as RentalTermSheet) || null
  );
  const savedSaleTermsRef = useRef<SaleTermSheet | null>(
    (machine?.sale_term_sheet as SaleTermSheet) || null
  );

  const updateRentalScope = <K extends keyof RentalTermSheet>(key: K, value: RentalTermSheet[K]) => {
    setRentalTerms((prev) => ({ ...(prev || DEFAULT_RENTAL_TERMS), [key]: value }));
  };

  const handleSerialPlateUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setIsUploadingPlate(true);
    setPlateUploadError(null);
    try {
      const fd = new FormData();
      fd.append("file", file);
      const { data } = await apiClient.post<{ storage_path: string; url: string }>("/vendor/upload-serial-plate", fd);
      setValue("serial_plate_photo_url", data.storage_path, { shouldValidate: true, shouldDirty: true });
      setPlatePreviewUrl(data.url || null);
      if (rtoError) setRtoError(null);
    } catch (err: any) {
      const detail = err.response?.data?.detail;
      const msg = typeof detail === "string" ? detail : (err.message || "Failed to upload nameplate photo.");
      setPlateUploadError(msg);
    } finally {
      setIsUploadingPlate(false);
    }
  };

  const initialDuration = parseDuration(machine?.min_rental_duration);
  const [durationValue, setDurationValue] = useState<number | "">(initialDuration.value);
  const [durationUnit, setDurationUnit] = useState<"hours" | "days" | "weeks" | "months">(initialDuration.unit);

  const {
    register,
    handleSubmit,
    watch,
    getValues,
    trigger,
    setValue,
    formState: { errors, isSubmitting, isDirty },
    reset,
  } = useForm<FormData>({
    resolver: zodResolver(schema) as any,
    defaultValues: machine
      ? {
          title: machine.title || "",
          make: machine.make || "",
          model: machine.model || "",
          year_of_manufacture: machine.year_of_manufacture,
          condition: machine.condition,
          running_condition: machine.running_condition || "running",
          hmr: machine.hmr ?? undefined,
          ownership_type: machine.ownership_type || "owner",
          category_id: machine.category_id || "",
          capacity_specs: machine.capacity_specs || "",
          description: machine.description || "",
          listing_type: machine.listing_type || "rent",
          min_rental_duration: machine.min_rental_duration ?? undefined,
          availability: machine.availability ?? true,
          city: machine.city || "",
          state: machine.state || "",
          rental_price_hourly: machine.rental_price_hourly ?? undefined,
          rental_price_daily: machine.rental_price_daily ?? undefined,
          rental_price_weekly: machine.rental_price_weekly ?? undefined,
          rental_price_monthly: machine.rental_price_monthly ?? undefined,
          purchase_price: machine.purchase_price ?? undefined,
          contact_for_price: machine.contact_for_price ?? false,
          is_negotiable: machine.is_negotiable ?? false,
          is_rto_registered: machine.is_rto_registered ?? true,
          registration_number: machine.registration_number || "",
          chassis_number: machine.chassis_number || "",
          machine_serial_no: machine.machine_serial_no || "",
          serial_plate_photo_url: machine.serial_plate_photo_url || "",
        }
      : EMPTY_FORM_VALUES,
  });

  const handleDurationChange = (val: number | "", unit: "hours" | "days" | "weeks" | "months") => {
    setDurationValue(val);
    setDurationUnit(unit);
    if (val === "" || val <= 0) {
      setValue("min_rental_duration", undefined, { shouldValidate: true, shouldDirty: true });
    } else {
      const singularUnit = unit.replace(/s$/, "");
      const formatted = `${val} ${val === 1 ? singularUnit : unit}`;
      setValue("min_rental_duration", formatted, { shouldValidate: true, shouldDirty: true });
    }
  };

  // Register make & model for schema validation
  useEffect(() => {
    register("make");
    register("model");
    register("min_rental_duration");
  }, [register]);

  // Apply defaults only in term-sheet step (step 4) if not already set for active listing types, and fetch previous terms
  useEffect(() => {
    if (step === 4) {
      const currentListingType = watch("listing_type");
      const isRent = currentListingType === "rent" || currentListingType === "both";
      const isSale = currentListingType === "sale" || currentListingType === "both";

      if (isRent) {
        setRentalTerms((prev) => prev ?? DEFAULT_RENTAL_TERMS);
      }
      if (isSale) {
        setSaleTerms((prev) => prev ?? DEFAULT_SALE_TERMS);
      }
      apiClient.get<any[]>("/vendor/listings-previous-terms")
        .then((r) => setPreviousListingsTerms(r.data || []))
        .catch(() => {});
    }
  }, [step, watch]);

  // Synchronize form when editing existing machine
  useEffect(() => {
    if (machine) {
      reset({
        title: machine.title || "",
        make: machine.make || "",
        model: machine.model || "",
        year_of_manufacture: machine.year_of_manufacture,
        condition: machine.condition,
        running_condition: machine.running_condition || "running",
        hmr: machine.hmr ?? undefined,
        ownership_type: machine.ownership_type || "owner",
        category_id: machine.category_id || "",
        capacity_specs: machine.capacity_specs || "",
        description: machine.description || "",
        listing_type: (machine.listing_type as "rent" | "sale" | "both") || "rent",
        min_rental_duration: machine.min_rental_duration ?? undefined,
        availability: machine.availability ?? true,
        city: machine.city || "",
        state: machine.state || "",
        rental_price_hourly: machine.rental_price_hourly ?? undefined,
        rental_price_daily: machine.rental_price_daily ?? undefined,
        rental_price_weekly: machine.rental_price_weekly ?? undefined,
        rental_price_monthly: machine.rental_price_monthly ?? undefined,
        purchase_price: machine.purchase_price ?? undefined,
        contact_for_price: machine.contact_for_price ?? false,
        is_negotiable: machine.is_negotiable ?? false,
        is_rto_registered: machine.is_rto_registered ?? true,
        registration_number: machine.registration_number || "",
        chassis_number: machine.chassis_number || "",
        machine_serial_no: machine.machine_serial_no || "",
        serial_plate_photo_url: machine.serial_plate_photo_url || "",
      });
      if (machine.rental_price_hourly) setSelectedDuration("hourly");
      else if (machine.rental_price_daily) setSelectedDuration("daily");
      else if (machine.rental_price_weekly) setSelectedDuration("weekly");
      else if (machine.rental_price_monthly) setSelectedDuration("monthly");

      if (machine.min_rental_duration) {
        const parsed = parseDuration(machine.min_rental_duration);
        setDurationValue(parsed.value);
        setDurationUnit(parsed.unit);
      }
      if (machine.serial_plate_photo_url && machine.serial_plate_photo_url.startsWith("http")) {
        setPlatePreviewUrl(machine.serial_plate_photo_url);
      }
      setSavedId(machine.id);
    }
  }, [machine, reset]);

  // ── Master data dynamic catalog ────────────────────────────
  const OTHER_OPTION = "__other__";
  const [selectedMake, setSelectedMake] = useState<string>("");
  const [customMake, setCustomMake] = useState<string>("");
  const [selectedModel, setSelectedModel] = useState<string>("");
  const [customModel, setCustomModel] = useState<string>("");

  const { data: dynamicCatalog = [] } = useQuery<EquipmentMasterItem[]>({
    queryKey: ["master-catalog"],
    queryFn: async () => {
      try {
        const res = await apiClient.get<EquipmentMasterItem[]>("/categories/master-catalog");
        return res.data;
      } catch {
        return [];
      }
    },
    staleTime: 60_000,
  });

  const sortedCategories = useMemo(() => sortCategoriesAlphabetical(categories), [categories]);
  const selectedCategoryId = watch("category_id");
  const selectedCategory = categories.find((c) => c.id === selectedCategoryId);
  const availableMakes = getMakesForCategory(selectedCategory?.name, dynamicCatalog);
  const availableModels = getModelsForMake(
    selectedMake === OTHER_OPTION ? "" : selectedMake,
    selectedCategory?.name,
    dynamicCatalog
  );

  // Sync initial make & model when editing
  useEffect(() => {
    if (machine) {
      if (machine.make) {
        const isKnown = availableMakes.some((m) => m.toLowerCase() === machine.make.toLowerCase());
        if (isKnown) {
          const match = availableMakes.find((m) => m.toLowerCase() === machine.make.toLowerCase()) || machine.make;
          setSelectedMake(match);
          setCustomMake("");
        } else {
          setSelectedMake(OTHER_OPTION);
          setCustomMake(machine.make);
        }
      }
      if (machine.model) {
        const isKnownModel = availableModels.some((m) => m.model.toLowerCase() === machine.model.toLowerCase());
        if (isKnownModel) {
          const match = availableModels.find((m) => m.model.toLowerCase() === machine.model.toLowerCase())?.model || machine.model;
          setSelectedModel(match);
          setCustomModel("");
        } else {
          setSelectedModel(OTHER_OPTION);
          setCustomModel(machine.model);
        }
      }
    }
  }, [machine, availableMakes.length, dynamicCatalog.length]);

  const handleMakeChange = (val: string) => {
    setSelectedMake(val);
    if (val === OTHER_OPTION) {
      setValue("make", customMake || "", { shouldValidate: true, shouldDirty: true });
      setSelectedModel(OTHER_OPTION);
      setValue("model", customModel || "", { shouldValidate: true, shouldDirty: true });
    } else {
      setCustomMake("");
      setValue("make", val, { shouldValidate: true, shouldDirty: true });
      setSelectedModel("");
      setCustomModel("");
      setValue("model", "", { shouldValidate: true, shouldDirty: true });
    }
  };

  const handleModelChange = (val: string) => {
    setSelectedModel(val);
    if (val === OTHER_OPTION) {
      setValue("model", customModel || "", { shouldValidate: true, shouldDirty: true });
    } else {
      setCustomModel("");
      setValue("model", val, { shouldValidate: true, shouldDirty: true });
      const cap = getCapacityForModel(selectedMake, val, selectedCategory?.name, dynamicCatalog);
      if (cap && !watch("capacity_specs")) {
        setValue("capacity_specs", cap, { shouldValidate: true, shouldDirty: true });
      }
    }
  };

  const handleCustomMakeChange = (val: string) => {
    setCustomMake(val);
    setValue("make", val, { shouldValidate: true, shouldDirty: true });
  };

  const handleCustomModelChange = (val: string) => {
    setCustomModel(val);
    setValue("model", val, { shouldValidate: true, shouldDirty: true });
  };

  // ── Single Rate duration option (Hourly, Daily, Weekly, Monthly) ──
  const [selectedDuration, setSelectedDuration] = useState<"hourly" | "daily" | "weekly" | "monthly">(() => {
    if (machine) {
      if (machine.rental_price_hourly) return "hourly";
      if (machine.rental_price_daily) return "daily";
      if (machine.rental_price_weekly) return "weekly";
      if (machine.rental_price_monthly) return "monthly";
    }
    return "daily";
  });

  const [pricingError, setPricingError] = useState<string | null>(null);

  const selectDuration = (id: "hourly" | "daily" | "weekly" | "monthly") => {
    setSelectedDuration(id);
    if (id !== "hourly") setValue("rental_price_hourly", undefined);
    if (id !== "daily") setValue("rental_price_daily", undefined);
    if (id !== "weekly") setValue("rental_price_weekly", undefined);
    if (id !== "monthly") setValue("rental_price_monthly", undefined);
  };


  // ── Location helpers with multi-provider fallbacks ───────────
  const [pincode, setPincode] = useState("");
  const [pincodeStatus, setPincodeStatus] = useState<"idle" | "loading" | "ok" | "error">("idle");
  const [gpsStatus, setGpsStatus] = useState<"idle" | "loading" | "ok" | "error">("idle");

  const lookupPincode = useCallback(async (pin: string) => {
    if (pin.length !== 6 || !/^\d{6}$/.test(pin)) return;
    setPincodeStatus("loading");

    const applyLocation = (c: string, s: string) => {
      const cleanCity = c.trim().slice(0, 40);
      const cleanState = s.trim().slice(0, 40);
      setValue("city", cleanCity, { shouldValidate: true, shouldDirty: true });
      setValue("state", cleanState, { shouldValidate: true, shouldDirty: true });
      setPincodeStatus("ok");
    };

    // 1. Try internal Next.js API route (/api/pincode/[pin])
    try {
      const res = await fetch(`/api/pincode/${pin}`);
      if (res.ok) {
        const data = await res.json();
        if (data.success && data.city && data.state) {
          applyLocation(data.city, data.state);
          return;
        }
      }
    } catch {
      /* fallback to direct APIs */
    }

    // 2. Direct Fallback: api.postalpincode.in (with generous 8s timeout)
    try {
      const res = await fetch(`https://api.postalpincode.in/pincode/${pin}`, { signal: AbortSignal.timeout(8000) });
      const data = await res.json();
      if (Array.isArray(data) && data[0]?.Status === "Success" && data[0]?.PostOffice?.length > 0) {
        const po = data[0].PostOffice.find((o: { BranchType?: string }) => o.BranchType?.includes("Sub") || o.BranchType?.includes("Head")) || data[0].PostOffice[0];
        const city = (po.District || po.Block || po.Name || "").replace(/\./g, "").trim();
        const state = (po.State || "").replace(/\./g, "").trim();
        if (city && state) {
          applyLocation(city, state);
          return;
        }
      }
    } catch {
      /* fallback */
    }

    // 3. Direct Fallback: Nominatim OpenStreetMap
    try {
      const res = await fetch(
        `https://nominatim.openstreetmap.org/search?postalcode=${pin}&country=India&format=json&addressdetails=1`,
        { signal: AbortSignal.timeout(6000) }
      );
      if (res.ok) {
        const data = await res.json();
        if (Array.isArray(data) && data.length > 0) {
          const addr = data[0].address || {};
          const city = (addr.city || addr.town || addr.city_district || addr.district || addr.county || addr.state_district || "").trim();
          const state = (addr.state || "").trim();
          if (city || state) {
            applyLocation(city || state, state || city);
            return;
          }
        }
      }
    } catch {
      /* fallback */
    }

    setPincodeStatus("error");
  }, [setValue]);

  const fetchGpsLocation = useCallback(async () => {
    setGpsStatus("loading");

    const applyLocation = (districtName: string, stateName: string, pin?: string) => {
      // Clean up District name (e.g. "Pune District" -> "Pune")
      const cleanDistrict = districtName
        .replace(/\s+district$/i, "")
        .replace(/\s+zila$/i, "")
        .trim()
        .slice(0, 40);
      const cleanState = stateName.trim().slice(0, 40);

      setValue("city", cleanDistrict, { shouldValidate: true, shouldDirty: true });
      setValue("state", cleanState, { shouldValidate: true, shouldDirty: true });
      setValue("latitude", undefined, { shouldValidate: false });
      setValue("longitude", undefined, { shouldValidate: false });
      if (pin && /^\d{6}$/.test(pin.trim())) {
        setPincode(pin.trim());
      }
      setGpsStatus("ok");
    };

    // Helper for IP-based geolocation fallback
    const fallbackToIpLocation = async (): Promise<boolean> => {
      // 1. Try internal Next.js API route (/api/detect-location)
      try {
        const res = await fetch("/api/detect-location", { signal: AbortSignal.timeout(5000) });
        if (res.ok) {
          const data = await res.json();
          if (data.success && (data.city || data.state)) {
            applyLocation(data.city, data.state, data.pincode);
            return true;
          }
        }
      } catch {
        /* fallback to client direct */
      }

      // 2. Direct client fallback: ipwho.is
      try {
        const res = await fetch("https://ipwho.is/", { signal: AbortSignal.timeout(4000) });
        if (res.ok) {
          const data = await res.json();
          if (data.success !== false && (data.city || data.region)) {
            applyLocation(data.city || data.region, data.region || data.city, data.postal);
            return true;
          }
        }
      } catch {
        /* fallback */
      }

      // 3. Direct client fallback: ip-api.com
      try {
        const res = await fetch("https://ip-api.com/json/", { signal: AbortSignal.timeout(4000) });
        if (res.ok) {
          const data = await res.json();
          if (data.status === "success" && (data.city || data.regionName)) {
            applyLocation(data.city || data.regionName, data.regionName || data.city, data.zip);
            return true;
          }
        }
      } catch {
        /* fail */
      }

      return false;
    };

    // Try Browser Geolocation if supported
    if (typeof navigator !== "undefined" && navigator.geolocation) {
      navigator.geolocation.getCurrentPosition(
        async (pos) => {
          const { latitude, longitude } = pos.coords;

          // 1. Try internal API route with coordinates
          try {
            const res = await fetch(`/api/detect-location?lat=${latitude}&lon=${longitude}`, {
              signal: AbortSignal.timeout(5000),
            });
            if (res.ok) {
              const data = await res.json();
              if (data.success && (data.city || data.state)) {
                applyLocation(data.city, data.state, data.pincode);
                return;
              }
            }
          } catch {
            /* try direct Nominatim */
          }

          // 2. Fallback to direct Nominatim reverse geocode
          try {
            const res = await fetch(
              `https://nominatim.openstreetmap.org/reverse?lat=${latitude}&lon=${longitude}&format=json&addressdetails=1`,
              { signal: AbortSignal.timeout(4000) }
            );
            if (res.ok) {
              const data = await res.json();
              const addr = data.address || {};
              const rawDistrict = addr.state_district || addr.district || addr.county || addr.city || addr.town || "";
              const state = addr.state || "";
              if (rawDistrict || state) {
                applyLocation(rawDistrict || state, state || rawDistrict, addr.postcode);
                return;
              }
            }
          } catch {
            /* proceed to IP fallback */
          }

          const ipSuccess = await fallbackToIpLocation();
          if (!ipSuccess) setGpsStatus("error");
        },
        async (err) => {
          console.warn("Browser GPS unavailable, falling back to IP location:", err.message);
          const ipSuccess = await fallbackToIpLocation();
          if (!ipSuccess) setGpsStatus("error");
        },
        { enableHighAccuracy: false, timeout: 6000, maximumAge: 300000 }
      );
    } else {
      // Browser doesn't support geolocation, use IP directly
      const ipSuccess = await fallbackToIpLocation();
      if (!ipSuccess) setGpsStatus("error");
    }
  }, [setValue]);

  const listingType = watch("listing_type");
  const contactForPrice = watch("contact_for_price");
  const watchedRegNo = watch("registration_number");
  const watchedChassisNo = watch("chassis_number");
  const watchedSerialNo = watch("machine_serial_no");
  const allValues = watch();

  // Check if equipment serial/registration number is already actively listed by another user
  useEffect(() => {
    const reg = (watchedRegNo || "").trim();
    const sr = (watchedSerialNo || "").trim();
    const ch = (watchedChassisNo || "").trim();
    if (reg.length < 3 && sr.length < 3 && ch.length < 3) {
      setDuplicateWarning(null);
      return;
    }

    let cancelled = false;
    const timer = setTimeout(async () => {
      try {
        const params = new URLSearchParams();
        if (reg.length >= 3) params.set("registration_number", reg);
        if (sr.length >= 3) params.set("machine_serial_no", sr);
        if (ch.length >= 3) params.set("chassis_number", ch);
        if (machine?.id) params.set("exclude_machine_id", machine.id);
        const { data } = await apiClient.get<{ is_duplicate: boolean; message: string | null }>(
          `/vendor/check-duplicate-equipment?${params.toString()}`
        );
        if (!cancelled) {
          setDuplicateWarning(
            data.is_duplicate
              ? data.message || "This equipment has already been enlisted by another user"
              : null
          );
        }
      } catch {
        if (!cancelled) setDuplicateWarning(null);
      }
    }, 450);

    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [watchedRegNo, watchedChassisNo, watchedSerialNo, machine?.id]);

  // Reset negotiable if vendor switches to Contact for Price
  useEffect(() => {
    if (contactForPrice) {
      setValue("is_negotiable", false);
    }
  }, [contactForPrice, setValue]);

  // ── Draft detection (create-only; excludes unsupported non-rent drafts) ──
  useEffect(() => {
    if (isEditingRoute) return;
    try {
      const raw = localStorage.getItem(DRAFT_KEY);
      if (raw) {
        const draft = JSON.parse(raw) as Partial<FormData> & {
          saved_id?: string | null;
          rental_term_sheet?: RentalTermSheet | null;
          sale_term_sheet?: SaleTermSheet | null;
        };
        const isSupportedListingType = !draft.listing_type || draft.listing_type === "rent";
        const hasData = !!(
          draft.saved_id ||
          draft.title?.trim() ||
          draft.make?.trim() ||
          draft.model?.trim() ||
          draft.category_id ||
          draft.description?.trim() ||
          draft.city?.trim() ||
          draft.state?.trim()
        );
        if (hasData && isSupportedListingType) {
          setAvailableDraft(draft);
        } else {
          localStorage.removeItem(DRAFT_KEY);
        }
      }
    } catch { /* ignore */ }
  }, [isEditingRoute]);

  const restoreDraft = (draft: Partial<FormData> & {
    saved_id?: string | null;
    rental_term_sheet?: RentalTermSheet | null;
    sale_term_sheet?: SaleTermSheet | null;
  }) => {
    if (draft.listing_type && draft.listing_type !== "rent") {
      return;
    }
    if (draft.rental_price_hourly) setSelectedDuration("hourly");
    else if (draft.rental_price_daily) setSelectedDuration("daily");
    else if (draft.rental_price_weekly) setSelectedDuration("weekly");
    else if (draft.rental_price_monthly) setSelectedDuration("monthly");

    if (draft.min_rental_duration) {
      const parsed = parseDuration(draft.min_rental_duration);
      setDurationValue(parsed.value);
      setDurationUnit(parsed.unit);
    }
    if (draft.make) {
      const isKnown = availableMakes.some((m) => m.toLowerCase() === draft.make?.toLowerCase());
      if (isKnown) {
        const match = availableMakes.find((m) => m.toLowerCase() === draft.make?.toLowerCase()) || draft.make;
        setSelectedMake(match);
        setCustomMake("");
      } else {
        setSelectedMake(OTHER_OPTION);
        setCustomMake(draft.make);
      }
    }
    if (draft.model) {
      const modelsForThisMake = getModelsForMake(draft.make, selectedCategory?.name, dynamicCatalog);
      const isKnownModel = modelsForThisMake.some((m) => m.model.toLowerCase() === draft.model?.toLowerCase());
      if (isKnownModel) {
        const match = modelsForThisMake.find((m) => m.model.toLowerCase() === draft.model?.toLowerCase())?.model || draft.model;
        setSelectedModel(match);
        setCustomModel("");
      } else {
        setSelectedModel(OTHER_OPTION);
        setCustomModel(draft.model);
      }
    }
    reset({ ...EMPTY_FORM_VALUES, ...draft, listing_type: "rent" });
    setSavedId(draft.saved_id ?? null);
    setRentalTerms(draft.rental_term_sheet ?? null);
    setSaleTerms(draft.sale_term_sheet ?? null);
    setHasUnsavedRestoredEdits(true);
    setAvailableDraft(null);
    setFeedbackMessage("Draft restored");
    setTimeout(() => setFeedbackMessage(null), 3000);
  };

  // Sync min_rental_duration default value
  useEffect(() => {
    if (!watch("min_rental_duration")) {
      const val = durationValue || 1;
      const unit = durationUnit || "days";
      const singularUnit = unit.replace(/s$/, "");
      const formatted = `${val} ${val === 1 ? singularUnit : unit}`;
      setValue("min_rental_duration", formatted, { shouldValidate: true });
    }
  }, [durationValue, durationUnit, setValue, watch]);

  // Autosave to localStorage 2s after last user change (including savedId & term sheets across steps)
  useEffect(() => {
    if (isEditingRoute || done || step === 3) return;
    if (autosaveTimer.current) clearTimeout(autosaveTimer.current);

    const hasData = !!(
      savedId ||
      allValues.title?.trim() ||
      allValues.make?.trim() ||
      allValues.model?.trim() ||
      allValues.category_id ||
      allValues.description?.trim() ||
      allValues.city?.trim() ||
      allValues.state?.trim()
    );

    if (!hasData) return;

    autosaveTimer.current = setTimeout(() => {
      try {
        localStorage.setItem(
          DRAFT_KEY,
          JSON.stringify({
            ...allValues,
            saved_id: savedId || null,
            rental_term_sheet: rentalTerms,
            sale_term_sheet: saleTerms,
          })
        );
        setDraftSaved(true);
        setTimeout(() => setDraftSaved(false), 2000);
      } catch { /* ignore */ }
    }, 2000);
    return () => { if (autosaveTimer.current) clearTimeout(autosaveTimer.current); };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [JSON.stringify(allValues), JSON.stringify(rentalTerms), JSON.stringify(saleTerms), savedId, isEditingRoute, done, step]);

  // Load categories
  useEffect(() => {
    apiClient.get<Category[]>("/categories").then((r) => setCategories(sortCategoriesAlphabetical(r.data)));
  }, []);

  // Step validation fields map
  const stepFields: Record<number, (keyof FormData)[]> = {
    0: [
      "title", "category_id", "make", "model", "year_of_manufacture",
      "condition", "running_condition", "ownership_type",
      "capacity_specs", "description"
    ],
    1: ["listing_type"],
    2: ["city", "state"],
  };

  const nextStep = async () => {
    // Validate Step 0 fields
    if (step === 0) {
      const valid = await trigger(stepFields[0]);
      if (!valid) return;

      const isRto = watch("is_rto_registered");
      if (isRto) {
        const reg = watch("registration_number");
        if (!reg || reg.trim().length < 3) {
          setRtoError("Registration number is required for RTO registered equipment.");
          return;
        }
      } else {
        const sr = watch("machine_serial_no");
        if (!sr || sr.trim().length < 3) {
          setRtoError("Machine serial number is required for non-registrable equipment.");
          return;
        }
        const plate = watch("serial_plate_photo_url");
        if (!plate) {
          setRtoError("Serial number plate photo is mandatory for machine age validation.");
          return;
        }
      }
      setRtoError(null);
    }

    // Validate Step 1 fields
    if (step === 1) {
      setPricingError(null);
      if (!isEditingRoute) {
        setValue("listing_type", "rent");
      }
      const stepListingType = watch("listing_type");
      const requiresRentPricing = stepListingType === "rent" || stepListingType === "both";
      const requiresSalePricing = stepListingType === "sale" || stepListingType === "both";

      if (requiresRentPricing) {
        // Ensure min_rental_duration is properly set for rental/both listings
        const val = durationValue || 1;
        const unit = durationUnit || "days";
        const singularUnit = unit.replace(/s$/, "");
        const formatted = `${val} ${val === 1 ? singularUnit : unit}`;
        setValue("min_rental_duration", formatted, { shouldValidate: true });

        const validDuration = await trigger("min_rental_duration");
        if (!validDuration) return;
      }

      if (!contactForPrice) {
        if (requiresRentPricing) {
          let currentRate: number | undefined;
          if (selectedDuration === "hourly") currentRate = watch("rental_price_hourly");
          else if (selectedDuration === "daily") currentRate = watch("rental_price_daily");
          else if (selectedDuration === "weekly") currentRate = watch("rental_price_weekly");
          else if (selectedDuration === "monthly") currentRate = watch("rental_price_monthly");

          if (currentRate === undefined || currentRate === null || isNaN(currentRate) || currentRate <= 0) {
            setPricingError(`Please enter a valid ${selectedDuration} rental rate or check 'Contact for price'.`);
            return;
          }

          // Clean up unselected rates
          if (selectedDuration !== "hourly") setValue("rental_price_hourly", undefined);
          if (selectedDuration !== "daily") setValue("rental_price_daily", undefined);
          if (selectedDuration !== "weekly") setValue("rental_price_weekly", undefined);
          if (selectedDuration !== "monthly") setValue("rental_price_monthly", undefined);
        } else {
          setValue("rental_price_hourly", undefined);
          setValue("rental_price_daily", undefined);
          setValue("rental_price_weekly", undefined);
          setValue("rental_price_monthly", undefined);
        }

        if (requiresSalePricing) {
          const salePrice = watch("purchase_price");
          if (salePrice === undefined || salePrice === null || isNaN(salePrice) || salePrice <= 0) {
            setPricingError("Please enter a valid purchase price or check 'Contact for price'.");
            return;
          }
        }
      } else {
        setValue("rental_price_hourly", undefined);
        setValue("rental_price_daily", undefined);
        setValue("rental_price_weekly", undefined);
        setValue("rental_price_monthly", undefined);
        if (requiresSalePricing) {
          setValue("purchase_price", undefined);
        }
      }
    }

    setStep((s) => Math.min(s + 1, STEPS.length - 1));
    scrollToTop();
  };

  const onInvalid = (fieldErrors: Record<string, unknown>) => {
    // Jump to the first step containing errors if submitted from step 2
    const step0Fields = stepFields[0];
    const hasStep0Error = step0Fields.some((f) => fieldErrors[f]);
    if (hasStep0Error) {
      setStep(0);
      scrollToTop();
      return;
    }
    if (fieldErrors.listing_type || fieldErrors.min_rental_duration || fieldErrors.purchase_price || fieldErrors.rental_price_hourly || fieldErrors.rental_price_daily || fieldErrors.rental_price_weekly || fieldErrors.rental_price_monthly) {
      setStep(1);
      scrollToTop();
      return;
    }
  };

  const hasTermSheetChanges =
    JSON.stringify(rentalTerms ?? null) !== JSON.stringify(savedRentalTermsRef.current) ||
    JSON.stringify(saleTerms ?? null) !== JSON.stringify(savedSaleTermsRef.current);

  const finalizeSavedBaseline = (
    submittedValues: FormData,
    submittedRental: RentalTermSheet | null,
    submittedSale: SaleTermSheet | null
  ) => {
    savedRentalTermsRef.current = submittedRental ?? null;
    savedSaleTermsRef.current = submittedSale ?? null;
    if (JSON.stringify(getValues()) === JSON.stringify(submittedValues)) {
      setHasUnsavedRestoredEdits(false);
      reset(submittedValues);
    } else {
      // Preserve edits made while request was in flight so they remain dirty until saved
      setHasUnsavedRestoredEdits(true);
      reset(submittedValues, { keepValues: true, keepErrors: true });
    }
  };

  const clearSavedDraftIfCreateFlow = () => {
    if (autosaveTimer.current) clearTimeout(autosaveTimer.current);
    if (!isEditingRoute) {
      localStorage.removeItem(DRAFT_KEY);
    }
  };

  const onSubmit = async (payload: any) => {
    setServerError(null);
    try {
      // Ensure only the chosen duration rate is passed (and others explicitly null to clear old rate in DB)
      const cleanPayload: Record<string, any> = { ...payload };
      if (!cleanPayload.contact_for_price) {
        if (selectedDuration !== "hourly") cleanPayload.rental_price_hourly = null;
        if (selectedDuration !== "daily") cleanPayload.rental_price_daily = null;
        if (selectedDuration !== "weekly") cleanPayload.rental_price_weekly = null;
        if (selectedDuration !== "monthly") cleanPayload.rental_price_monthly = null;
        cleanPayload.is_negotiable = Boolean(cleanPayload.is_negotiable);
      } else {
        cleanPayload.rental_price_hourly = null;
        cleanPayload.rental_price_daily = null;
        cleanPayload.rental_price_weekly = null;
        cleanPayload.rental_price_monthly = null;
        cleanPayload.is_negotiable = false;
      }
      cleanPayload.is_rto_registered = watch("is_rto_registered");
      cleanPayload.registration_number = watch("registration_number") || null;
      cleanPayload.chassis_number = watch("chassis_number") || null;
      cleanPayload.machine_serial_no = watch("machine_serial_no") || null;
      cleanPayload.serial_plate_photo_url = watch("serial_plate_photo_url") || null;
      if (isEditing && machine) {
        const isRent = cleanPayload.listing_type === "rent" || cleanPayload.listing_type === "both";
        const isSale = cleanPayload.listing_type === "sale" || cleanPayload.listing_type === "both";
        // Preserve stored terms unless vendor changed them
        const activeRental = rentalTerms !== null ? rentalTerms : machine.rental_term_sheet;
        const activeSale = saleTerms !== null ? saleTerms : machine.sale_term_sheet;
        cleanPayload.rental_term_sheet = isRent ? activeRental : null;
        cleanPayload.sale_term_sheet = isSale ? activeSale : null;
        cleanPayload.has_custom_terms = calculateHasCustomTerms(
          cleanPayload.rental_term_sheet,
          cleanPayload.sale_term_sheet
        );
      } else {
        // In the non-edit branch, preserve term sheets already saved or reviewed instead of always clearing them, while continuing to omit unreviewed terms
        const isRent = cleanPayload.listing_type === "rent" || cleanPayload.listing_type === "both";
        const isSale = cleanPayload.listing_type === "sale" || cleanPayload.listing_type === "both";
        cleanPayload.rental_term_sheet = (isRent && rentalTerms) ? rentalTerms : null;
        cleanPayload.sale_term_sheet = (isSale && saleTerms) ? saleTerms : null;
        cleanPayload.has_custom_terms = calculateHasCustomTerms(
          cleanPayload.rental_term_sheet,
          cleanPayload.sale_term_sheet
        );
      }

      const submittedSnapshot = getValues();
      const submittedRental = (cleanPayload.rental_term_sheet as RentalTermSheet | null) ?? null;
      const submittedSale = (cleanPayload.sale_term_sheet as SaleTermSheet | null) ?? null;

      const targetEditId = machine?.id || savedId;
      if (isEditing && targetEditId) {
        await apiClient.put(`/vendor/listings/${targetEditId}`, cleanPayload);
        finalizeSavedBaseline(submittedSnapshot, submittedRental, submittedSale);
        await queryClient.invalidateQueries({ queryKey: ["vendor-listing", targetEditId] });
        await queryClient.invalidateQueries({ queryKey: ["vendor-listings"] });
        if (saveAction === "photos") {
          setFeedbackMessage("Location & changes saved");
          setTimeout(() => setFeedbackMessage(null), 3000);
          setStep(3); // Advance to Photos step
          scrollToTop();
        } else {
          clearSavedDraftIfCreateFlow();
          setDone(true);
          scrollToTop();
          setTimeout(() => router.push("/dashboard/vendor/listings"), 1500);
        }
      } else {
        const { data } = await apiClient.post<Machine>("/vendor/listings", cleanPayload);
        setSavedId(data.id);
        finalizeSavedBaseline(submittedSnapshot, submittedRental, submittedSale);
        await queryClient.invalidateQueries({ queryKey: ["vendor-listings"] });
        localStorage.setItem(
          DRAFT_KEY,
          JSON.stringify({
            ...submittedSnapshot,
            saved_id: data.id,
            rental_term_sheet: rentalTerms,
            sale_term_sheet: saleTerms,
          })
        );
        setStep(3); // Move to photo upload step
        scrollToTop();
      }
    } catch (err: any) {
      const detail = err.response?.data?.detail;
      const msg = typeof detail === "string" ? detail : (err instanceof Error ? err.message : "Something went wrong.");
      setServerError(msg);
      scrollToTop();
    }
  };

  const buildFullUpdatePayload = (payload: Record<string, any>) => {
    const cleanPayload: Record<string, any> = { ...payload };
    if (!cleanPayload.contact_for_price) {
      if (selectedDuration !== "hourly") cleanPayload.rental_price_hourly = null;
      if (selectedDuration !== "daily") cleanPayload.rental_price_daily = null;
      if (selectedDuration !== "weekly") cleanPayload.rental_price_weekly = null;
      if (selectedDuration !== "monthly") cleanPayload.rental_price_monthly = null;
      cleanPayload.is_negotiable = Boolean(cleanPayload.is_negotiable);
    } else {
      cleanPayload.rental_price_hourly = null;
      cleanPayload.rental_price_daily = null;
      cleanPayload.rental_price_weekly = null;
      cleanPayload.rental_price_monthly = null;
      cleanPayload.is_negotiable = false;
    }
    cleanPayload.is_rto_registered = watch("is_rto_registered");
    cleanPayload.registration_number = watch("registration_number") || null;
    cleanPayload.chassis_number = watch("chassis_number") || null;
    cleanPayload.machine_serial_no = watch("machine_serial_no") || null;
    cleanPayload.serial_plate_photo_url = watch("serial_plate_photo_url") || null;
    const isRent = cleanPayload.listing_type === "rent" || cleanPayload.listing_type === "both";
    const isSale = cleanPayload.listing_type === "sale" || cleanPayload.listing_type === "both";
    cleanPayload.rental_term_sheet = isRent ? (rentalTerms || DEFAULT_RENTAL_TERMS) : null;
    cleanPayload.sale_term_sheet = isSale ? (saleTerms || DEFAULT_SALE_TERMS) : null;
    cleanPayload.has_custom_terms = calculateHasCustomTerms(
      cleanPayload.rental_term_sheet,
      cleanPayload.sale_term_sheet
    );
    return cleanPayload;
  };

  const handleSaveTermSheetAndFinish = async () => {
    const targetId = savedId || machine?.id;
    if (!targetId) return;
    setIsSavingTerms(true);
    setServerError(null);
    try {
      const needsFullFormSave = isDirty || hasUnsavedRestoredEdits || hasTermSheetChanges;
      if (needsFullFormSave) {
        if (!(await trigger(stepFields[0]))) {
          setStep(0);
          scrollToTop();
          setIsSavingTerms(false);
          return;
        }
        if (!(await trigger(stepFields[1]))) {
          setStep(1);
          scrollToTop();
          setIsSavingTerms(false);
          return;
        }
        if (!(await trigger(stepFields[2]))) {
          setStep(2);
          scrollToTop();
          setIsSavingTerms(false);
          return;
        }
        const submittedSnapshot = getValues();
        const fullPayload = buildFullUpdatePayload(submittedSnapshot);
        await apiClient.put(`/vendor/listings/${targetId}`, fullPayload);
        finalizeSavedBaseline(
          submittedSnapshot,
          (fullPayload.rental_term_sheet as RentalTermSheet | null) ?? null,
          (fullPayload.sale_term_sheet as SaleTermSheet | null) ?? null
        );
      } else {
        const currentListingType = watch("listing_type");
        const isRent = currentListingType === "rent" || currentListingType === "both";
        const isSale = currentListingType === "sale" || currentListingType === "both";

        const finalRentalTerms = isRent ? (rentalTerms || DEFAULT_RENTAL_TERMS) : null;
        const finalSaleTerms = isSale ? (saleTerms || DEFAULT_SALE_TERMS) : null;
        const hasCustom = calculateHasCustomTerms(finalRentalTerms, finalSaleTerms);

        await apiClient.put(`/vendor/listings/${targetId}`, {
          rental_term_sheet: finalRentalTerms,
          sale_term_sheet: finalSaleTerms,
          has_custom_terms: hasCustom,
        });
        savedRentalTermsRef.current = finalRentalTerms;
        savedSaleTermsRef.current = finalSaleTerms;
      }
      await queryClient.invalidateQueries({ queryKey: ["vendor-listing", targetId] });
      await queryClient.invalidateQueries({ queryKey: ["vendor-listings"] });
      clearSavedDraftIfCreateFlow();
      setDone(true);
      scrollToTop();
      setTimeout(() => router.push("/dashboard/vendor/listings"), 1500);
    } catch (err: any) {
      const detail = err.response?.data?.detail;
      const msg = typeof detail === "string" ? detail : (err.message || "Failed to save term sheet.");
      setServerError(msg);
      scrollToTop();
    } finally {
      setIsSavingTerms(false);
    }
  };

  const handleStep3SaveAndExit = async () => {
    const targetId = savedId || machine?.id;
    if ((isDirty || hasUnsavedRestoredEdits || hasTermSheetChanges) && targetId) {
      if (!(await trigger(stepFields[0]))) {
        setStep(0);
        scrollToTop();
        return;
      }
      if (!(await trigger(stepFields[1]))) {
        setStep(1);
        scrollToTop();
        return;
      }
      if (!(await trigger(stepFields[2]))) {
        setStep(2);
        scrollToTop();
        return;
      }
      setIsSavingTerms(true);
      setServerError(null);
      try {
        const submittedSnapshot = getValues();
        const fullPayload = buildFullUpdatePayload(submittedSnapshot);
        await apiClient.put(`/vendor/listings/${targetId}`, fullPayload);
        finalizeSavedBaseline(
          submittedSnapshot,
          (fullPayload.rental_term_sheet as RentalTermSheet | null) ?? null,
          (fullPayload.sale_term_sheet as SaleTermSheet | null) ?? null
        );
        await queryClient.invalidateQueries({ queryKey: ["vendor-listing", targetId] });
        await queryClient.invalidateQueries({ queryKey: ["vendor-listings"] });
      } catch (err: any) {
        const detail = err.response?.data?.detail;
        setServerError(typeof detail === "string" ? detail : (err.message || "Failed to save changes."));
        scrollToTop();
        return;
      } finally {
        setIsSavingTerms(false);
      }
    }
    clearSavedDraftIfCreateFlow();
    setDone(true);
    setTimeout(() => router.push("/dashboard/vendor/listings"), 1500);
  };

  const discardDraft = () => {
    if (autosaveTimer.current) clearTimeout(autosaveTimer.current);
    localStorage.removeItem(DRAFT_KEY);
    setSelectedDuration("daily");
    setDurationValue(1);
    setDurationUnit("days");
    setPincode("");
    setPincodeStatus("idle");
    setGpsStatus("idle");
    setPricingError(null);
    setServerError(null);
    setAvailableDraft(null);
    setSelectedMake("");
    setCustomMake("");
    setSelectedModel("");
    setCustomModel("");
    setRentalTerms(null);
    setSaleTerms(null);
    savedRentalTermsRef.current = null;
    savedSaleTermsRef.current = null;
    setSavedId(null);
    setHasUnsavedRestoredEdits(false);
    reset(EMPTY_FORM_VALUES);
    setStep(0);
    setFeedbackMessage("Draft discarded");
    setTimeout(() => setFeedbackMessage(null), 3000);
  };

  if (done) {
    return (
      <div className="rounded-3xl border border-border bg-card p-12 text-center">
        <div className="mx-auto flex h-20 w-20 items-center justify-center rounded-full bg-emerald-500/10">
          <CheckCircle className="h-10 w-10 text-emerald-400" />
        </div>
        <h2 className="mt-6 text-2xl font-semibold">
          {isEditing ? "Changes saved!" : "Listing submitted!"}
        </h2>
        <p className="mt-2 text-sm text-muted-foreground">
          {isEditing
            ? "Your listing has been updated successfully."
            : "Your machine is now pending admin review. We'll notify you once it's approved."}
        </p>
      </div>
    );
  }

  const isPendingPrimaryApproval =
    Boolean(user?.company_id) && user?.is_company_primary === false && user?.company_approved === false;

  if (isPendingPrimaryApproval) {
    return (
      <div className="rounded-3xl border border-amber-500/30 bg-amber-500/10 p-8 text-center space-y-4">
        <div className="mx-auto flex h-14 w-14 items-center justify-center rounded-full bg-amber-500/20 text-amber-600 dark:text-amber-300">
          <AlertTriangle className="h-7 w-7" />
        </div>
        <h2 className="text-xl font-semibold text-foreground">
          Primary User Approval Required
        </h2>
        <p className="mx-auto max-w-lg text-sm text-muted-foreground">
          Your account was registered as an Additional User under your company&apos;s GSTIN/PAN. Your company&apos;s Primary User must approve your account before you can post or edit equipment listings on behalf of the company.
        </p>
        <div>
          <Button type="button" variant="outline" onClick={() => router.push("/dashboard/vendor/listings")}>
            Back to My Listings
          </Button>
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-6">
      {/* Unsaved draft prompt banner (if previous session draft exists) */}
      {!isEditingRoute && availableDraft && (
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 rounded-2xl border border-primary/25 bg-primary/5 p-4 text-sm animate-in fade-in duration-300">
          <div className="flex items-center gap-2.5">
            <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary">
              <Sparkles className="h-4 w-4" />
            </div>
            <div>
              <p className="text-xs sm:text-sm font-medium text-foreground">
                Found an unsaved draft from a previous session
              </p>
              <p className="text-[11px] sm:text-xs text-muted-foreground">
                {availableDraft.title ? `"${availableDraft.title}"` : "Untitled machine draft"}
              </p>
            </div>
          </div>
          <div className="flex items-center gap-2 self-end sm:self-auto">
            <button
              type="button"
              onClick={() => restoreDraft(availableDraft)}
              className="rounded-lg bg-primary px-3 py-1.5 text-xs font-semibold text-primary-foreground hover:bg-primary/90 transition shadow-sm cursor-pointer"
            >
              Restore Draft
            </button>
            <button
              type="button"
              onClick={() => {
                localStorage.removeItem(DRAFT_KEY);
                setAvailableDraft(null);
                setFeedbackMessage("Draft deleted");
                setTimeout(() => setFeedbackMessage(null), 3000);
              }}
              className="rounded-lg border border-border bg-background px-3 py-1.5 text-xs font-medium text-muted-foreground hover:text-destructive hover:bg-muted transition cursor-pointer"
            >
              Discard
            </button>
          </div>
        </div>
      )}

      {/* Step indicator */}
      <div className="flex items-center gap-2">
        {STEPS.map((s, i) => {
          const isAccessible = i <= step || (isEditing && !(isDirty || hasUnsavedRestoredEdits || hasTermSheetChanges));
          return (
            <div key={s.id} className="flex items-center gap-2 flex-1">
              <button
                type="button"
                onClick={() => isAccessible && setStep(i)}
                className={cn(
                  "flex h-8 w-8 items-center justify-center rounded-full text-sm font-semibold transition-all flex-shrink-0",
                  i === step && "bg-primary text-primary-foreground shadow-lg shadow-primary/30",
                  i < step && "bg-emerald-500 text-white cursor-pointer",
                  isEditing && i !== step && "border border-primary/50 text-foreground hover:bg-primary/10 cursor-pointer",
                  !isEditing && i > step && "bg-muted text-muted-foreground cursor-not-allowed"
                )}
              >
                {i < step ? "✓" : i + 1}
              </button>
              <button
                type="button"
                onClick={() => isAccessible && setStep(i)}
                disabled={!isAccessible}
                className={cn(
                  "text-xs font-medium hidden sm:block text-left transition-colors",
                  i === step ? "text-foreground font-bold" : "text-muted-foreground",
                  isAccessible && "hover:text-primary cursor-pointer"
                )}
              >
                {s.label}
              </button>
              {i < STEPS.length - 1 && (
                <div className={cn("h-px flex-1 mx-1", i < step ? "bg-emerald-500" : "bg-border")} />
              )}
            </div>
          );
        })}
      </div>

      {/* Draft autosave indicator */}
      {!isEditing && (
        <div className="flex items-center justify-between">
          <div className={cn(
            "flex items-center gap-1.5 text-xs transition-all duration-500",
            feedbackMessage ? "text-amber-500 font-medium" : draftSaved ? "text-emerald-500" : "text-muted-foreground/50"
          )}>
            {feedbackMessage ? (
              <span>✓ {feedbackMessage}</span>
            ) : draftSaved ? (
              <><Save className="h-3 w-3" />Draft saved</>
            ) : (
              <><CloudOff className="h-3 w-3" />Auto-saving draft…</>
            )}
          </div>
          <button
            type="button"
            onClick={discardDraft}
            className="text-xs text-muted-foreground hover:text-destructive transition-colors cursor-pointer"
          >
            Discard draft
          </button>
        </div>
      )}

      <div className="rounded-3xl border border-border bg-card p-6 lg:p-8">
        <form onSubmit={handleSubmit(onSubmit, onInvalid)}>
          {/* ── Step 0: Details ─────────────────────────────── */}
          {step === 0 && (
            <div className="space-y-5">
              <h2 className="text-lg font-semibold mb-6">Machine Details</h2>

              <div className="grid gap-5 sm:grid-cols-2">
                <Field label="Listing Title *" error={errors.title?.message}>
                  <Input
                    placeholder="e.g. JCB 3CX Backhoe Loader 2021"
                    error={!!errors.title}
                    {...register("title")}
                  />
                </Field>
                <Field label="Category *" error={errors.category_id?.message}>
                  <Select error={!!errors.category_id} {...register("category_id")} defaultValue="">
                    <option value="" disabled>Select category...</option>
                    {sortedCategories.map((c) => (
                      <option key={c.id} value={c.id}>{c.name}</option>
                    ))}
                  </Select>
                </Field>

                {/* Make Dropdown strictly from Excel/Master Catalog */}
                <Field 
                  label="Make / Brand *" 
                  error={errors.make?.message} 
                  hint={selectedMake === OTHER_OPTION ? "Specify your custom brand name below" : "Select brand strictly from master catalog or choose Other"}
                >
                  <div className="space-y-2">
                    <Select
                      value={selectedMake}
                      onChange={(e) => handleMakeChange(e.target.value)}
                      error={!!errors.make && !customMake}
                    >
                      <option value="" disabled>Select Make / Brand...</option>
                      {availableMakes
                        .filter((m) => m.toLowerCase().trim() !== "other" && m !== OTHER_OPTION)
                        .map((m) => (
                          <option key={m} value={m}>{m}</option>
                        ))}
                      <option value={OTHER_OPTION}>Other (Not in list)</option>
                    </Select>
                    {selectedMake === OTHER_OPTION && (
                      <Input
                        placeholder="Please specify Make / Brand name *"
                        value={customMake}
                        onChange={(e) => handleCustomMakeChange(e.target.value)}
                        error={!!errors.make}
                        className="animate-in fade-in zoom-in-95 duration-150"
                      />
                    )}
                  </div>
                </Field>

                {/* Model Dropdown strictly from Excel/Master Catalog */}
                <Field 
                  label="Model *" 
                  error={errors.model?.message} 
                  hint={selectedModel === OTHER_OPTION ? "Specify your custom model name below" : "Select model strictly from catalog or choose Other"}
                >
                  <div className="space-y-2">
                    <Select
                      value={selectedModel}
                      onChange={(e) => handleModelChange(e.target.value)}
                      disabled={!selectedMake || selectedMake === OTHER_OPTION}
                      error={!!errors.model && !customModel}
                    >
                      {!selectedMake ? (
                        <option value="">Select a Make first...</option>
                      ) : selectedMake === OTHER_OPTION ? (
                        <option value={OTHER_OPTION}>Other (Custom Make)</option>
                      ) : (
                        <>
                          <option value="" disabled>Select Model...</option>
                          {availableModels
                            .filter((item) => item.model.toLowerCase().trim() !== "other" && item.model !== OTHER_OPTION)
                            .map((item) => (
                              <option key={item.model} value={item.model}>
                                {item.model} {item.capacity ? `(${item.capacity})` : ""}
                              </option>
                            ))}
                          <option value={OTHER_OPTION}>Other (Not in list)</option>
                        </>
                      )}
                    </Select>
                    {(selectedModel === OTHER_OPTION || selectedMake === OTHER_OPTION) && (
                      <Input
                        placeholder="Please specify Model name *"
                        value={customModel}
                        onChange={(e) => handleCustomModelChange(e.target.value)}
                        error={!!errors.model}
                        className="animate-in fade-in zoom-in-95 duration-150"
                      />
                    )}
                  </div>
                </Field>

                {/* Year of Manufacture — Cannot be in future */}
                <Field label="Year of Manufacture *" error={errors.year_of_manufacture?.message}>
                  <Input
                    type="number"
                    placeholder={`e.g. ${CURRENT_YEAR - 2}`}
                    min={1980}
                    max={CURRENT_YEAR}
                    onKeyDown={(e) => {
                      if (e.key === "-" || e.key === "e" || e.key === "+") e.preventDefault();
                    }}
                    error={!!errors.year_of_manufacture}
                    {...register("year_of_manufacture", { valueAsNumber: true })}
                  />
                </Field>


                <Field label="Condition *" error={errors.condition?.message}>
                  <Select error={!!errors.condition} {...register("condition")} defaultValue="">
                    <option value="" disabled>Select condition...</option>
                    <option value="new">New</option>
                    <option value="excellent">Excellent</option>
                    <option value="good">Good</option>
                    <option value="fair">Fair</option>
                  </Select>
                </Field>

                <Field label="Running Status *" error={errors.running_condition?.message}>
                  <Select error={!!errors.running_condition} {...register("running_condition")} defaultValue="">
                    <option value="" disabled>Select running status...</option>
                    <option value="running">Running</option>
                    <option value="not_running">Not Running</option>
                  </Select>
                </Field>

                {/* HMR — Restrict negative */}
                <Field label="Hours Meter Reading (HMR)" error={errors.hmr?.message} hint="Optional (Recommended if selling)">
                  <Input
                    type="number"
                    placeholder="e.g. 4500"
                    min={0}
                    onKeyDown={(e) => {
                      if (e.key === "-" || e.key === "e" || e.key === "+") e.preventDefault();
                    }}
                    error={!!errors.hmr}
                    {...register("hmr", { valueAsNumber: true })}
                  />
                </Field>

                <Field label="Ownership Type *" error={errors.ownership_type?.message}>
                  <Select error={!!errors.ownership_type} {...register("ownership_type")} defaultValue="">
                    <option value="" disabled>Select ownership type...</option>
                    <option value="owner">Direct Owner</option>
                    <option value="dealer">Dealer / Broker</option>
                  </Select>
                </Field>

                {/* Capacity & Specs in Row 5 Column 2 */}
                <Field 
                  label="Capacity & Specs *" 
                  error={errors.capacity_specs?.message} 
                  hint='e.g. "20 ton, 1.2m³ bucket, 136 HP"'
                >
                  <Input
                    placeholder="e.g. 20 ton, 1.2m³ bucket, 136 HP"
                    error={!!errors.capacity_specs}
                    {...register("capacity_specs")}
                  />
                </Field>
              </div>

              {/* ── RTO Registration & Age Validation ── */}
              <div className="rounded-2xl border border-border/80 bg-muted/20 p-5 space-y-4">
                <div className="flex items-start justify-between gap-2 flex-wrap">
                  <div>
                    <h3 className="text-sm font-semibold text-foreground flex items-center gap-1.5">
                      <ShieldCheck className="h-4 w-4 text-primary" />
                      Registration & Machine Identification (Age Validation)
                    </h3>
                    <p className="text-xs text-muted-foreground mt-0.5">
                      Specify whether this equipment is road/commercial RTO registered or off-road plant & machinery.
                    </p>
                  </div>
                  <span className="text-[11px] font-medium text-amber-500 bg-amber-500/10 border border-amber-500/20 px-2 py-0.5 rounded-full">
                    Required for Verification
                  </span>
                </div>

                {/* Radio selection */}
                <div className="grid sm:grid-cols-2 gap-3 pt-1">
                  <button
                    type="button"
                    onClick={() => {
                      setValue("is_rto_registered", true, { shouldValidate: true, shouldDirty: true });
                      setRtoError(null);
                    }}
                    className={cn(
                      "flex items-start gap-3 p-3.5 rounded-xl border text-left transition-all cursor-pointer",
                      watch("is_rto_registered")
                        ? "border-primary bg-primary/10 shadow-sm ring-1 ring-primary/30"
                        : "border-border bg-background hover:bg-muted/50"
                    )}
                  >
                    <input
                      type="radio"
                      className="mt-0.5 text-primary focus:ring-primary"
                      checked={Boolean(watch("is_rto_registered"))}
                      onChange={() => setValue("is_rto_registered", true)}
                    />
                    <div>
                      <p className="text-sm font-medium text-foreground">RTO Registered</p>
                      <p className="text-xs text-muted-foreground mt-0.5 leading-relaxed">
                        Commercial or road-registered vehicles (Cranes, Excavators, Tippers, Transit Mixers, etc.)
                      </p>
                    </div>
                  </button>

                  <button
                    type="button"
                    onClick={() => {
                      setValue("is_rto_registered", false, { shouldValidate: true, shouldDirty: true });
                      setRtoError(null);
                    }}
                    className={cn(
                      "flex items-start gap-3 p-3.5 rounded-xl border text-left transition-all cursor-pointer",
                      !watch("is_rto_registered")
                        ? "border-amber-500 bg-amber-500/10 shadow-sm ring-1 ring-amber-500/30"
                        : "border-border bg-background hover:bg-muted/50"
                    )}
                  >
                    <input
                      type="radio"
                      className="mt-0.5 text-amber-500 focus:ring-amber-500"
                      checked={!watch("is_rto_registered")}
                      onChange={() => setValue("is_rto_registered", false)}
                    />
                    <div>
                      <p className="text-sm font-medium text-foreground">Non-Registrable Heavy Equipment</p>
                      <p className="text-xs text-muted-foreground mt-0.5 leading-relaxed">
                        Off-road plant & machinery (DG Sets, Compactors, Concrete Pumps, Piling Rigs, etc.)
                      </p>
                    </div>
                  </button>
                </div>

                {/* Conditional Inputs */}
                {watch("is_rto_registered") ? (
                  <div className="grid gap-4 sm:grid-cols-2 pt-2 animate-in fade-in duration-200">
                    <Field
                      label="Vehicle Registration Number *"
                      hint="e.g. MH 12 AB 1234 (Masked for customer privacy on public search)"
                      error={rtoError && !watch("registration_number") ? rtoError : undefined}
                    >
                      <Input
                        placeholder="e.g. MH 12 AB 1234"
                        value={watch("registration_number") || ""}
                        onChange={(e) => {
                          setValue("registration_number", e.target.value.toUpperCase(), { shouldValidate: true, shouldDirty: true });
                          if (rtoError) setRtoError(null);
                        }}
                      />
                    </Field>
                    <Field
                      label="Chassis Number / VIN"
                      hint="17-character chassis number for RTO database cross-check"
                    >
                      <Input
                        placeholder="e.g. MAT1234567890ABCD"
                        value={watch("chassis_number") || ""}
                        onChange={(e) => setValue("chassis_number", e.target.value.toUpperCase(), { shouldValidate: true, shouldDirty: true })}
                      />
                    </Field>
                  </div>
                ) : (
                  <div className="space-y-4 pt-2 animate-in fade-in duration-200">
                    <Field
                      label="Machine Serial Number (Chassis / Body Sr No) *"
                      hint="Stamped on metal body / nameplate (e.g. CAT0320DHKL12345)"
                      error={rtoError && !watch("machine_serial_no") ? rtoError : undefined}
                    >
                      <Input
                        placeholder="e.g. CAT0320DHKL12345"
                        value={watch("machine_serial_no") || ""}
                        onChange={(e) => {
                          setValue("machine_serial_no", e.target.value.toUpperCase(), { shouldValidate: true, shouldDirty: true });
                          if (rtoError) setRtoError(null);
                        }}
                      />
                    </Field>
                  </div>
                )}

                {/* Duplicate Equipment Warning (non-blocking — allows apply & flags for Admin review) */}
                {duplicateWarning && (
                  <div className="rounded-xl border border-amber-500/40 bg-amber-500/10 p-3.5 text-xs text-amber-700 dark:text-amber-300 flex items-start gap-2.5 animate-in fade-in">
                    <AlertTriangle className="h-4 w-4 text-amber-500 shrink-0 mt-0.5" />
                    <div className="space-y-1">
                      <p className="font-semibold">{duplicateWarning}</p>
                      <p className="text-[11px] opacity-90">
                        You may still submit this application. Our Admin team will flag this as a Duplicate Entry and request ownership proof (or written owner consent) from both parties before approval.
                      </p>
                    </div>
                  </div>
                )}

                {/* Dedicated Private Plate Photo Upload (Mandatory for Non-Registrable, Optional for RTO) */}
                <div className="space-y-2 pt-2">
                  <label className="text-sm font-medium text-foreground flex items-center justify-between flex-wrap gap-2">
                    <span>
                      {watch("is_rto_registered")
                        ? "Vehicle Registration / Number Plate Photo (Optional)"
                        : "Serial Number Plate / Nameplate Photo *"}
                    </span>
                    <span className="text-[11px] text-amber-500 font-semibold bg-amber-500/10 px-2 py-0.5 rounded">
                      🔒 Admin Only — Hidden from Customers
                    </span>
                  </label>
                  <p className="text-xs text-muted-foreground">
                    {watch("is_rto_registered")
                      ? "Optionally upload a close-up of the registration plate / chassis plate. Stored separately from public photos and visible only to Admin."
                      : "Upload a clear close-up photo of the metal specification / serial plate showing the Year of Manufacture. This photo is strictly hidden from customers and used only by Admin for age validation."}
                  </p>

                  {watch("serial_plate_photo_url") ? (
                    <div className="flex items-center gap-4 rounded-xl border border-emerald-500/40 bg-emerald-500/5 p-3">
                      {platePreviewUrl ? (
                        <img
                          src={platePreviewUrl}
                          alt="Plate Photo Preview"
                          className="h-16 w-24 object-cover rounded-lg border border-border bg-black/40"
                        />
                      ) : (
                        <div className="h-16 w-24 rounded-lg border border-border bg-muted/40 flex items-center justify-center text-muted-foreground text-[10px] text-center p-1 font-medium">
                          Plate photo stored
                        </div>
                      )}
                      <div className="flex-1 min-w-0">
                        <p className="text-xs font-semibold text-emerald-600 dark:text-emerald-400 flex items-center gap-1">
                          <CheckCircle className="h-3.5 w-3.5" /> Private verification photo attached
                        </p>
                        <p className="text-[11px] text-muted-foreground truncate">
                          Stored securely in admin-only verification storage.
                        </p>
                      </div>
                      <label className="text-xs font-medium text-primary hover:underline cursor-pointer">
                        Replace Photo
                        <input
                          type="file"
                          accept="image/jpeg,image/png,image/webp"
                          className="hidden"
                          onChange={handleSerialPlateUpload}
                        />
                      </label>
                    </div>
                  ) : (
                    <div className="rounded-xl border border-dashed border-border bg-background/50 p-6 text-center">
                      {isUploadingPlate ? (
                        <div className="flex flex-col items-center justify-center gap-2">
                          <Loader2 className="h-6 w-6 animate-spin text-primary" />
                          <p className="text-xs font-medium text-muted-foreground">Uploading verification plate photo securely...</p>
                        </div>
                      ) : (
                        <label className="flex flex-col items-center justify-center cursor-pointer gap-2">
                          <div className="h-10 w-10 rounded-full bg-primary/10 flex items-center justify-center text-primary">
                            <Upload className="h-5 w-5" />
                          </div>
                          <span className="text-xs font-semibold text-foreground">
                            {watch("is_rto_registered")
                              ? "Click to upload Registration / Plate photo (Admin Only)"
                              : "Click to upload Serial Number Plate photo"}
                          </span>
                          <span className="text-[11px] text-muted-foreground">
                            PNG, JPG or WebP up to 10MB
                          </span>
                          <input
                            type="file"
                            accept="image/jpeg,image/png,image/webp"
                            className="hidden"
                            onChange={handleSerialPlateUpload}
                          />
                        </label>
                      )}
                    </div>
                  )}
                  {plateUploadError && (
                    <p className="text-xs text-destructive">{plateUploadError}</p>
                  )}
                  {!watch("is_rto_registered") && rtoError && !watch("serial_plate_photo_url") && (
                    <p className="text-xs text-destructive">{rtoError}</p>
                  )}
                </div>
              </div>

              {/* Description spanning full width below 2-column grid */}
              <Field label="Description *" error={errors.description?.message} hint="Describe machine condition, working hours, attachments included.">
                <textarea
                  rows={5}
                  placeholder="e.g. Well-maintained machine. Used primarily for light site preparation. Full dealer service history available with valid fitness certificate and attachments..."
                  className={cn(
                    "w-full rounded-xl border bg-background px-4 py-3 text-sm outline-none transition-all resize-none placeholder:text-muted-foreground/50",
                    "focus:ring-2 focus:ring-primary/20 focus:border-primary",
                    errors.description ? "border-destructive" : "border-border"
                  )}
                  {...register("description")}
                />
                {errors.description && <p className="text-xs text-destructive">{errors.description.message}</p>}
              </Field>
            </div>
          )}

          {/* ── Step 1: Pricing ──────────────────────────────── */}
          {step === 1 && (
            <div className="space-y-6">
              <div>
                <h2 className="text-lg font-semibold">Pricing & Availability</h2>
                <p className="text-sm text-muted-foreground mt-1">
                  Specify your rental pricing — choose hourly, daily, weekly, or monthly rate.
                </p>
              </div>

              <div className="grid gap-5 sm:grid-cols-2">
                <Field label="Listing Type *" error={errors.listing_type?.message}>
                  <Select error={!!errors.listing_type} {...register("listing_type")} defaultValue="rent">
                    <option value="rent">For Rent</option>
                    {isEditingRoute && machine?.listing_type === "sale" && <option value="sale">For Sale</option>}
                    {isEditingRoute && machine?.listing_type === "both" && <option value="both">For Rent &amp; Sale</option>}
                  </Select>
                </Field>

                {(listingType === "rent" || listingType === "both") && (
                  <Field 
                    label="Minimum Rental Duration *" 
                    error={errors.min_rental_duration?.message}
                    hint="Set minimum period (e.g. 2 weeks, 3 months, 5 days, 12 hours)"
                  >
                    <div className="grid grid-cols-[1fr_1.4fr] gap-2.5">
                      <Input
                        type="number"
                        min={1}
                        max={365}
                        placeholder="e.g. 2"
                        value={durationValue}
                        onChange={(e) => {
                          const val = e.target.value === "" ? "" : Math.max(1, parseInt(e.target.value, 10) || 1);
                          handleDurationChange(val, durationUnit);
                        }}
                        onKeyDown={(e) => {
                          if (e.key === "-" || e.key === "e" || e.key === "+" || e.key === ".") e.preventDefault();
                        }}
                        error={!!errors.min_rental_duration}
                      />
                      <Select
                        value={durationUnit}
                        onChange={(e) => {
                          const unit = e.target.value as "hours" | "days" | "weeks" | "months";
                          handleDurationChange(durationValue === "" ? 1 : durationValue, unit);
                        }}
                        error={!!errors.min_rental_duration}
                      >
                        <option value="days">Days</option>
                        <option value="weeks">Weeks</option>
                        <option value="months">Months</option>
                        <option value="hours">Hours</option>
                      </Select>
                    </div>
                  </Field>
                )}
              </div>

              {!contactForPrice && (listingType === "sale" || listingType === "both") && (
                <div className="rounded-2xl border border-border bg-card/60 p-5">
                  <Field label="Purchase Price (₹) *" error={errors.purchase_price?.message} hint="Outright sale price for this equipment">
                    <Input
                      type="number"
                      placeholder="e.g. 2500000"
                      min={0}
                      onKeyDown={(e) => {
                        if (e.key === "-" || e.key === "e" || e.key === "+") e.preventDefault();
                      }}
                      error={!!errors.purchase_price}
                      {...register("purchase_price", { valueAsNumber: true })}
                    />
                  </Field>
                </div>
              )}

              {/* ── Single Rate Duration Selector for Rent ── */}
              {!contactForPrice && (listingType === "rent" || listingType === "both") && (
                <div className="space-y-4 rounded-2xl border border-border bg-card/60 p-5">
                  <div className="flex items-center justify-between flex-wrap gap-2">
                    <div>
                      <label className="text-sm font-semibold text-foreground">
                        Select Rate Duration
                      </label>
                      <p className="text-xs text-muted-foreground mt-0.5">
                        Choose which duration rate to set (Hourly, Daily, Weekly, or Monthly)
                      </p>
                    </div>
                  </div>

                  {/* Duration selection pills (Single selection) */}
                  <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
                    {[
                      { id: "hourly", label: "Hourly Rate", unit: "₹ / hour", icon: Clock },
                      { id: "daily", label: "Daily Rate", unit: "₹ / day", icon: Calendar },
                      { id: "weekly", label: "Weekly Rate", unit: "₹ / week", icon: CalendarDays },
                      { id: "monthly", label: "Monthly Rate", unit: "₹ / month", icon: CalendarRange },
                    ].map((dur) => {
                      const isSelected = selectedDuration === dur.id;
                      const Icon = dur.icon;
                      return (
                        <button
                          key={dur.id}
                          type="button"
                          onClick={() => selectDuration(dur.id as "hourly" | "daily" | "weekly" | "monthly")}
                          className={cn(
                            "relative flex flex-col items-start p-3.5 rounded-xl border text-left transition-all duration-200 cursor-pointer",
                            isSelected
                              ? "border-primary bg-primary/10 shadow-sm ring-1 ring-primary/40"
                              : "border-border bg-background/60 hover:border-primary/40 hover:bg-muted/30"
                          )}
                        >
                          <div className="flex items-center justify-between w-full mb-1.5">
                            <div className={cn(
                              "p-1.5 rounded-lg",
                              isSelected ? "bg-primary text-primary-foreground" : "bg-muted text-muted-foreground"
                            )}>
                              <Icon className="h-4 w-4" />
                            </div>
                            {isSelected && (
                              <span className="flex h-4 w-4 items-center justify-center rounded-full bg-primary text-primary-foreground text-[10px]">
                                <Check className="h-2.5 w-2.5 stroke-[3]" />
                              </span>
                            )}
                          </div>
                          <span className="font-semibold text-sm text-foreground">{dur.label}</span>
                          <span className="text-xs text-muted-foreground mt-0.5">{dur.unit}</span>
                        </button>
                      );
                    })}
                  </div>

                  {/* Active Single Rate Input Field */}
                  <div className="pt-2">
                    {selectedDuration === "hourly" && (
                      <Field label="Hourly Rate (₹) *" error={errors.rental_price_hourly?.message} hint="Price per hour of operation">
                        <Input
                          type="number"
                          placeholder="e.g. 800"
                          min={0}
                          onKeyDown={(e) => {
                            if (e.key === "-" || e.key === "e" || e.key === "+") e.preventDefault();
                          }}
                          error={!!errors.rental_price_hourly}
                          {...register("rental_price_hourly", { valueAsNumber: true })}
                        />
                      </Field>
                    )}

                    {selectedDuration === "daily" && (
                      <Field label="Daily Rate (₹) *" error={errors.rental_price_daily?.message} hint="Price per 8-hour / daily shift">
                        <Input
                          type="number"
                          placeholder="e.g. 4500"
                          min={0}
                          onKeyDown={(e) => {
                            if (e.key === "-" || e.key === "e" || e.key === "+") e.preventDefault();
                          }}
                          error={!!errors.rental_price_daily}
                          {...register("rental_price_daily", { valueAsNumber: true })}
                        />
                      </Field>
                    )}

                    {selectedDuration === "weekly" && (
                      <Field label="Weekly Rate (₹) *" error={errors.rental_price_weekly?.message} hint="Price per 7-day week">
                        <Input
                          type="number"
                          placeholder="e.g. 28000"
                          min={0}
                          onKeyDown={(e) => {
                            if (e.key === "-" || e.key === "e" || e.key === "+") e.preventDefault();
                          }}
                          error={!!errors.rental_price_weekly}
                          {...register("rental_price_weekly", { valueAsNumber: true })}
                        />
                      </Field>
                    )}

                    {selectedDuration === "monthly" && (
                      <Field label="Monthly Rate (₹) *" error={errors.rental_price_monthly?.message} hint="Price per 30-day month">
                        <Input
                          type="number"
                          placeholder="e.g. 90000"
                          min={0}
                          onKeyDown={(e) => {
                            if (e.key === "-" || e.key === "e" || e.key === "+") e.preventDefault();
                          }}
                          error={!!errors.rental_price_monthly}
                          {...register("rental_price_monthly", { valueAsNumber: true })}
                        />
                      </Field>
                    )}
                    {/* Negotiable Checkbox when entering price */}
                    <div className="mt-3 flex items-center gap-3 rounded-xl border border-border bg-background/80 px-4 py-3 transition-colors hover:border-primary/40">
                      <input
                        id="is_negotiable"
                        type="checkbox"
                        className="h-4 w-4 rounded accent-primary cursor-pointer"
                        {...register("is_negotiable")}
                      />
                      <div className="flex-1">
                        <label htmlFor="is_negotiable" className="text-sm font-semibold text-foreground cursor-pointer flex items-center gap-2">
                          Price is Negotiable
                          <span className="text-[11px] font-medium uppercase tracking-wider px-2 py-0.5 rounded-full bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border border-emerald-500/20">
                            Open to offers
                          </span>
                        </label>
                        <p className="text-xs text-muted-foreground mt-0.5">
                          Check this if you have specified a price and are ready to negotiate with prospective clients.
                        </p>
                      </div>
                    </div>

                    {/* Structured Rental Scope Considerations (Vendor vs Client Scope) */}
                    {(() => {
                      const activeScope = rentalTerms || DEFAULT_RENTAL_TERMS;
                      const scopeItems = [
                        {
                          label: "Operator Salary",
                          isVendor: activeScope.operators_included,
                          onToggle: (v: boolean) => updateRentalScope("operators_included", v),
                        },
                        {
                          label: "Operator Food",
                          isVendor: activeScope.operator_food === "vendor_provided",
                          onToggle: (v: boolean) => updateRentalScope("operator_food", v ? "vendor_provided" : "customer_provides"),
                          disabled: !activeScope.operators_included,
                        },
                        {
                          label: "Operator Accommodation",
                          isVendor: activeScope.operator_accommodation === "vendor_provided",
                          onToggle: (v: boolean) => updateRentalScope("operator_accommodation", v ? "vendor_provided" : "customer_provides"),
                          disabled: !activeScope.operators_included,
                        },
                        {
                          label: "Fuel",
                          isVendor: activeScope.fuel_included,
                          onToggle: (v: boolean) => updateRentalScope("fuel_included", v),
                        },
                        {
                          label: "Mobilization / Demobilization",
                          isVendor: activeScope.mob_demob_type === "free_over_3months",
                          onToggle: (v: boolean) => updateRentalScope("mob_demob_type", v ? "free_over_3months" : "customer_actuals"),
                        },
                        {
                          label: "Routine Maintenance",
                          isVendor: (activeScope.maintenance_scope || "vendor_scope") === "vendor_scope",
                          onToggle: (v: boolean) => updateRentalScope("maintenance_scope", v ? "vendor_scope" : "client_scope"),
                        },
                      ];

                      return (
                        <div className="mt-4 rounded-xl border border-border bg-muted/20 p-4 space-y-3">
                          <div>
                            <p className="text-xs font-semibold text-foreground uppercase tracking-wider">
                              Rental Considerations — Scope Breakdown
                            </p>
                            <p className="text-[11px] text-muted-foreground mt-0.5">
                              Specify what is included in the above rental rate (Vendor&apos;s Scope vs Client&apos;s Scope). You can refine full shift/SLA details in the Term Sheet step.
                            </p>
                          </div>
                          <div className="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-3">
                            {scopeItems.map((item) => (
                              <div
                                key={item.label}
                                className={cn(
                                  "rounded-lg border border-border bg-background p-2.5 space-y-2",
                                  item.disabled && "opacity-50 pointer-events-none"
                                )}
                              >
                                <p className="text-xs font-semibold text-foreground">{item.label}</p>
                                <div className="grid grid-cols-2 gap-1.5">
                                  <button
                                    type="button"
                                    disabled={Boolean(item.disabled)}
                                    onClick={() => item.onToggle(true)}
                                    className={cn(
                                      "rounded-md px-2 py-1 text-[11px] font-medium border transition cursor-pointer disabled:cursor-not-allowed",
                                      item.isVendor
                                        ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-600 dark:text-emerald-400 font-semibold"
                                        : "border-border bg-muted/30 text-muted-foreground hover:bg-muted"
                                    )}
                                  >
                                    Vendor Scope
                                  </button>
                                  <button
                                    type="button"
                                    disabled={Boolean(item.disabled)}
                                    onClick={() => item.onToggle(false)}
                                    className={cn(
                                      "rounded-md px-2 py-1 text-[11px] font-medium border transition cursor-pointer disabled:cursor-not-allowed",
                                      !item.isVendor
                                        ? "border-amber-500/40 bg-amber-500/15 text-amber-600 dark:text-amber-400 font-semibold"
                                        : "border-border bg-muted/30 text-muted-foreground hover:bg-muted"
                                    )}
                                  >
                                    Client Scope
                                  </button>
                                </div>
                              </div>
                            ))}
                          </div>
                        </div>
                      );
                    })()}
                  </div>
                </div>
              )}

              {/* Pricing error alert */}
              {pricingError && (
                <div className="rounded-xl border border-destructive/30 bg-destructive/10 p-3.5 text-xs text-destructive flex items-center gap-2">
                  <span>⚠️</span>
                  <span>{pricingError}</span>
                </div>
              )}

              <div className="flex items-center gap-3 rounded-xl border border-border bg-muted/30 px-4 py-3">
                <input
                  id="contact_for_price"
                  type="checkbox"
                  className="h-4 w-4 rounded accent-primary"
                  {...register("contact_for_price")}
                />
                <div>
                  <label htmlFor="contact_for_price" className="text-sm font-medium cursor-pointer">
                    Contact for price
                  </label>
                  <p className="text-xs text-muted-foreground">Price will be shown as "Contact vendor" instead of an upfront amount</p>
                </div>
              </div>

              <div className="flex items-center gap-3 rounded-xl border border-border bg-muted/30 px-4 py-3">
                <input
                  id="availability"
                  type="checkbox"
                  className="h-4 w-4 rounded accent-primary"
                  {...register("availability")}
                />
                <div>
                  <label htmlFor="availability" className="text-sm font-medium cursor-pointer">
                    Available now
                  </label>
                  <p className="text-xs text-muted-foreground">Uncheck if currently booked or unavailable for deployment</p>
                </div>
              </div>
            </div>
          )}

          {/* ── Step 2: Location ─────────────────────────────── */}
          {step === 2 && (
            <div className="space-y-5">
              <h2 className="text-lg font-semibold mb-2">Location</h2>
              <p className="text-sm text-muted-foreground mb-4">
                Enter your pincode for auto-fill, or use GPS — or type directly.
              </p>

              {/* ── Pincode lookup ── */}
              <div className="space-y-1.5">
                <label className="text-sm font-medium text-foreground">Pincode</label>
                <div className="relative flex gap-2">
                  <div className="relative flex-1">
                    <input
                      type="text"
                      inputMode="numeric"
                      maxLength={6}
                      placeholder="e.g. 411014"
                      value={pincode}
                      onChange={(e) => {
                        const val = e.target.value.replace(/\D/g, "").slice(0, 6);
                        setPincode(val);
                        setPincodeStatus("idle");
                        if (val.length === 6) lookupPincode(val);
                      }}
                      className={cn(
                        "w-full rounded-xl border bg-background px-4 py-2.5 pr-10 text-sm outline-none transition-all",
                        "focus:ring-2 focus:ring-primary/20 focus:border-primary",
                        pincodeStatus === "error" ? "border-destructive" : "border-border"
                      )}
                    />
                    <div className="absolute right-3 top-1/2 -translate-y-1/2">
                      {pincodeStatus === "loading" && <Loader2 className="h-4 w-4 animate-spin text-muted-foreground" />}
                      {pincodeStatus === "ok" && <CheckCircle className="h-4 w-4 text-emerald-500" />}
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={() => lookupPincode(pincode)}
                    disabled={pincode.length !== 6 || pincodeStatus === "loading"}
                    className="inline-flex items-center gap-1.5 rounded-xl border border-border bg-background px-3 py-2.5 text-sm font-medium hover:bg-muted transition disabled:opacity-40"
                  >
                    <Search className="h-3.5 w-3.5" />
                    Fill
                  </button>
                </div>
                {pincodeStatus === "error" && (
                  <p className="text-xs text-destructive">Could not auto-verify PIN code. You can enter City and State manually below.</p>
                )}
                {pincodeStatus === "ok" && (
                  <p className="text-xs text-emerald-600 dark:text-emerald-400">
                    ✓ Location auto-filled: {watch("city") ? `${watch("city")}, ` : ""}{watch("state")}
                  </p>
                )}
              </div>

              {/* ── Divider ── */}
              <div className="flex items-center gap-3 my-1">
                <div className="flex-1 h-px bg-border" />
                <span className="text-xs text-muted-foreground">or</span>
                <div className="flex-1 h-px bg-border" />
              </div>

              {/* ── GPS button ── */}
              <button
                type="button"
                onClick={fetchGpsLocation}
                disabled={gpsStatus === "loading"}
                className={cn(
                  "w-full flex items-center justify-center gap-2 rounded-xl border py-2.5 text-sm font-medium transition",
                  gpsStatus === "ok"
                    ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-600 dark:text-emerald-400"
                    : gpsStatus === "error"
                    ? "border-destructive/40 bg-destructive/10 text-destructive"
                    : "border-border hover:bg-muted"
                )}
              >
                {gpsStatus === "loading" ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <LocateFixed className="h-4 w-4" />
                )}
                {gpsStatus === "loading" ? "Detecting district…" :
                 gpsStatus === "ok" ? "District detected ✓" :
                 gpsStatus === "error" ? "Could not detect district — enter manually" :
                 "Detect District (Current Location)"}
              </button>

              {/* ── Divider ── */}
              <div className="flex items-center gap-3 my-1">
                <div className="flex-1 h-px bg-border" />
                <span className="text-xs text-muted-foreground">or enter manually</span>
                <div className="flex-1 h-px bg-border" />
              </div>

              {/* ── District + State manual fields (Restricted to 40 chars) ── */}
              <div className="grid gap-5 sm:grid-cols-2">
                <Field label="District *" error={errors.city?.message} hint="District / Region name (Max 40 chars)">
                  <Input
                    placeholder="e.g. Pune"
                    maxLength={40}
                    error={!!errors.city}
                    {...register("city")}
                  />
                </Field>
                <Field label="State *" error={errors.state?.message} hint="Max 40 characters">
                  <Input
                    placeholder="e.g. Maharashtra"
                    maxLength={40}
                    error={!!errors.state}
                    {...register("state")}
                  />
                </Field>
              </div>

              <div className="rounded-xl border border-amber-500/20 bg-amber-500/5 p-4 text-sm text-amber-600 dark:text-amber-400 flex items-start gap-2.5">
                <span className="text-base leading-none">📍</span>
                <span>
                  <strong>Privacy Protected:</strong> Only your <strong>district and state</strong> are shown on listings. Your exact street address and high-precision coordinates are never stored or exposed.
                </span>
              </div>
            </div>
          )}

          {/* ── Step 3: Photos ───────────────────────────────── */}
          {step === 3 && (
            <div className="space-y-5">
              <h2 className="text-lg font-semibold mb-2">Photos</h2>
              <p className="text-sm text-muted-foreground mb-6">
                Add up to 10 photos. The first photo marked as "Cover" will be shown in search results.
                {!savedId && " Your listing was saved — now add photos."}
              </p>

              {savedId ? (
                <ImageUploader
                  machineId={savedId}
                  existingImages={machine?.images}
                />
              ) : (
                <div className="rounded-2xl border border-dashed border-border bg-muted/30 p-10 text-center text-sm text-muted-foreground">
                  Complete the previous steps and submit to unlock photo upload.
                </div>
              )}
            </div>
          )}

          {/* ── Step 4: Term Sheet ───────────────────────────── */}
          {step === 4 && (
            <TermSheetFormStep
              listingType={watch("listing_type")}
              rentalTerms={rentalTerms}
              setRentalTerms={setRentalTerms}
              saleTerms={saleTerms}
              setSaleTerms={setSaleTerms}
              previousListings={previousListingsTerms}
            />
          )}

          {/* ── Error ────────────────────────────────────────── */}
          {serverError && (
            <div className="mt-6 rounded-xl border border-destructive/30 bg-destructive/10 p-4 text-sm text-destructive">
              {serverError}
            </div>
          )}

          {/* ── Navigation ───────────────────────────────────── */}
          <div className="flex items-center justify-between mt-8 pt-6 border-t border-border flex-wrap gap-3">
            <Button
              type="button"
              variant="outline"
              onClick={() => setStep((s) => Math.max(s - 1, 0))}
              disabled={step === 0}
              className="gap-2"
            >
              <ChevronLeft className="h-4 w-4" /> Back
            </Button>

            <div className="flex items-center gap-2.5">
              {step < 2 && (
                <Button type="button" onClick={nextStep} className="btn-amber-glow gap-2">
                  Next <ChevronRight className="h-4 w-4" />
                </Button>
              )}

              {step === 2 && (
                <>
                  {isEditing && (
                    <Button
                      type="submit"
                      variant="outline"
                      disabled={isSubmitting}
                      onClick={() => setSaveAction("finish")}
                      className="gap-2 border-border cursor-pointer"
                    >
                      <Save className="h-4 w-4" /> Save & Exit
                    </Button>
                  )}
                  <Button
                    type="submit"
                    className="btn-amber-glow gap-2 cursor-pointer"
                    disabled={isSubmitting}
                    onClick={() => setSaveAction("photos")}
                  >
                    {isSubmitting ? (
                      <><Loader2 className="h-4 w-4 animate-spin" /> Saving...</>
                    ) : (
                      <>
                        <Save className="h-4 w-4" />
                        {isEditing ? "Save & Go to Photos" : "Save & Add Photos"}
                        <ChevronRight className="h-4 w-4" />
                      </>
                    )}
                  </Button>
                </>
              )}

              {step === 3 && (
                <div className="flex items-center gap-2">
                  {isEditing && (
                    <Button
                      type="button"
                      variant="outline"
                      disabled={isSavingTerms}
                      className="cursor-pointer"
                      onClick={handleStep3SaveAndExit}
                    >
                      Save &amp; Exit
                    </Button>
                  )}
                  <Button
                    type="button"
                    className="btn-amber-glow gap-2 cursor-pointer"
                    onClick={() => {
                      setStep(4);
                      scrollToTop();
                    }}
                  >
                    Continue to Term Sheet <ChevronRight className="h-4 w-4" />
                  </Button>
                </div>
              )}

              {step === 4 && (
                <div className="flex items-center gap-2">
                  <Button
                    type="button"
                    className="btn-amber-glow gap-2 cursor-pointer"
                    disabled={isSavingTerms}
                    onClick={handleSaveTermSheetAndFinish}
                  >
                    {isSavingTerms ? (
                      <><Loader2 className="h-4 w-4 animate-spin" /> Saving...</>
                    ) : (
                      <>
                        <CheckCircle className="h-4 w-4" />
                        {isEditing ? "Save & Update Listing" : "Complete & Submit for Review"}
                      </>
                    )}
                  </Button>
                </div>
              )}
            </div>
          </div>
        </form>
      </div>
    </div>
  );
}
