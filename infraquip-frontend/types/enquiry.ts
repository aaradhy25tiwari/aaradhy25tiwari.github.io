export interface PublicLead {
  id: string;
  requirement_type: string;
  location_of_use?: string;
  required_from?: string;
  machine_title?: string;
  machine_category?: string;
  created_at: string;
  customer_first_name: string;
}

export interface EnquiryMessage {
  id: string;
  sender_id: string;
  message_text: string;
  attachment_url?: string;
  is_read: boolean;
  created_at: string;
}

export interface ListedRatesSummary {
  rental_price_hourly?: number | null;
  rental_price_daily?: number | null;
  rental_price_weekly?: number | null;
  rental_price_monthly?: number | null;
  purchase_price?: number | null;
  contact_for_price?: boolean;
  is_negotiable?: boolean;
  rental_term_sheet?: Record<string, string | boolean | number | null | undefined> | null;
  sale_term_sheet?: Record<string, string | boolean | number | null | undefined> | null;
}

export interface CounterOfferItem {
  id: string;
  sender_id: string;
  sender_role: "vendor" | "customer";
  proposed_rate: number;
  rate_unit: "hourly" | "daily" | "weekly" | "monthly" | "sale";
  duration_value?: number | null;
  duration_unit?: string | null;
  terms_note?: string | null;
  status: "pending" | "accepted" | "rejected" | "superseded";
  created_at: string;
  responded_at?: string | null;
}

export interface Enquiry {
  id: string;
  enquiry_number?: string;
  machine_id?: string;
  vendor_id: string;
  customer_id: string;
  requirement_type: string;
  customer_company?: string;
  required_from?: string;
  duration_unit?: string;
  duration_value?: number;
  required_duration_days?: number;
  location_of_use?: string;
  pincode?: string;
  message?: string;
  status: string;
  is_read_by_vendor: boolean;
  machine_title?: string;
  machine_slug?: string;
  customer_name?: string;
  listed_rates?: ListedRatesSummary | null;
  negotiation_offers?: CounterOfferItem[];
  messages: EnquiryMessage[];
  created_at: string;
  updated_at: string;
}
