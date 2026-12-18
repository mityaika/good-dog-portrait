export type PetPresentation = 'neutral' | 'female' | 'male';
export type SupportTopic =
  | 'order_help'
  | 'upload_requirements'
  | 'hd_delivery'
  | 'gallery_access'
  | 'checkout_payment'
  | 'print_shipping'
  | 'privacy_deletion'
  | 'other';

export interface ValidationResult {
  allowed: boolean;
  dog_count: number;
  human_count: number;
  quality_score: number;
  face_visible: boolean;
  reasons: string[];
}

export interface UploadResponse {
  upload_id: string;
  validation: ValidationResult;
  normalized_asset_id?: string;
  face_crop_asset_id?: string;
  cleanup_method?: 'none' | 'crop' | 'mask';
  faces_masked?: number;
  face_privacy_requested?: boolean;
  prepared_thumbnail_url?: string | null;
}

export interface StyleOut {
  key: string;
  name: string;
  description: string;
}

export interface PublicConfig {
  max_upload_bytes?: number;
  photo_cleanup_enabled?: boolean;
  face_privacy_available?: boolean;
  support_email: string;
  hd_price_label: string;
  app_name: string;
  brand_name: string;
  public_site_url: string;
  public_api_url: string;
  print_package_options?: PrintOptionOut[];
}

export interface SupportRequest {
  email: string;
  topic: SupportTopic;
  message: string;
  order_id?: string | null;
  page_url?: string | null;
}

export interface SupportRequestResponse {
  status: 'sent';
}

export interface PreviewImageOut {
  id: string;
  style_key: string;
  slot_index: number;
  image_url: string;
  selected: boolean;
  render_status?: 'partial' | 'ready';
}

export interface PreviewResponse {
  quota?: { verified: boolean; daily_limit: number; daily_remaining: number; upload_remaining: number | null; resets_at: string };
  preview_set_id: string;
  status: string;
  presentation: PetPresentation;
  expected_image_count?: number;
  failed_slot_indexes?: number[];
  error_message?: string;
  retry_after_seconds?: number | null;
  images: PreviewImageOut[];
}

export interface AuthStartResponse {
  status: string;
  dev_code?: string;
}

export interface AuthVerifyResponse {
  user_id: string;
  email: string;
  csrf_token: string;
}

export interface CheckoutResponse {
  order_id: string;
  checkout_url: string;
  payment_status: string;
  print_order_id?: string | null;
}

export interface PrintAddress {
  line1: string;
  line2: string;
  city: string;
  state: string;
  postal_code: string;
  country: string;
}

export interface PrintRecipient {
  email: string;
  name: string;
  phone: string;
  address: PrintAddress;
}

export interface PrintShippingRate {
  id: string;
  name: string;
  rate_cents: number;
  rate_label: string;
  currency: string;
  min_delivery_date?: string | null;
  max_delivery_date?: string | null;
  min_delivery_days?: number | null;
  max_delivery_days?: number | null;
  delivery_label: string;
  display_label: string;
}

export interface PrintShippingRatesResponse {
  rates: PrintShippingRate[];
}

export interface PrintCheckoutContext {
  recipient?: PrintRecipient;
  shippingRate?: PrintShippingRate;
  sessionId?: string | null;
  accessToken?: string | null;
}

export interface PreviewShare {
  share_id: string;
  preview_image_id: string;
  share_url: string;
  image_url: string;
}

export interface OrderOut {
  id: string;
  product_type: string;
  payment_status: string;
  render_status: string;
  checkout_url?: string;
  created_at: string;
  preview_image_url?: string;
  final_render?: {
    image_url: string;
    format: string;
    width: number;
    height: number;
  };
  print_options?: PrintOptionOut[];
  print_orders?: PrintOrderOut[];
}

export interface PrintOptionOut {
  sku: string;
  title: string;
  size_label: string;
  retail_price_label: string;
  charged_price_label: string;
  hd_credit_label: string;
}

export interface PrintOrderOut {
  id: string;
  sku: string;
  title: string;
  size_label: string;
  payment_status: string;
  status: string;
  retail_price_label: string;
  charged_price_label: string;
  shipping_price_label?: string | null;
  shipping_method_name?: string | null;
  shipping_delivery_label?: string | null;
  print_proof_url?: string | null;
  created_at: string;
  provider_error_message?: string | null;
  tracking_url?: string | null;
  tracking_number?: string | null;
}

export interface GalleryItem {
  order: OrderOut;
  preview_image_url: string;
  gallery_thumbnail_url?: string | null;
  gallery_image_kind?: 'final_thumbnail' | 'pending' | 'support_needed' | 'payment_failed';
  style_key: string;
  style_name: string;
  can_complete_payment?: boolean;
  can_retry_payment?: boolean;
  can_resume_render?: boolean;
  can_remove?: boolean;
}
