import { HttpClient, HttpHeaders, HttpParams } from '@angular/common/http';
import { Injectable, signal } from '@angular/core';
import { map, of, tap } from 'rxjs';
import {
  AuthStartResponse,
  AuthVerifyResponse,
  CheckoutResponse,
  GalleryItem,
  OrderOut,
  PetPresentation,
  PrintCheckoutContext,
  PrintOptionOut,
  PrintRecipient,
  PrintShippingRate,
  PrintShippingRatesResponse,
  PreviewResponse,
  PreviewShare,
  PublicConfig,
  StyleOut,
  SupportRequest,
  SupportRequestResponse,
  UploadResponse
} from '../models';
import { AnalyticsService } from './analytics.service';

import { assetValidBeyondMargin, SignedAssetCache } from './signed-asset-cache';

const API_BASE = '/api';

@Injectable({ providedIn: 'root' })
export class ApiService {
  csrfToken = signal<string | null>(localStorage.getItem('csrfToken') || this.cookieValue('dps_csrf'));
  supportEmail = signal('support@example.com');
  hdPriceLabel = signal('$9.99');
  appName = signal('Good Dog Portrait');
  brandName = signal('Good Dog Portrait');
  publicSiteUrl = signal(window.location.origin);
  publicApiUrl = signal(window.location.origin + '/api');
  printPackageOptions = signal<PrintOptionOut[]>([]);
  private readonly browserAssetUrlCache = new SignedAssetCache();
  photoCleanupEnabled = signal(false);
  facePrivacyAvailable = signal(false);
  maxUploadBytes = signal<number | null>(null);

  constructor(
    private readonly http: HttpClient,
    private readonly analytics: AnalyticsService
  ) {}

  styles() {
    return this.http.get<StyleOut[]>(`${API_BASE}/styles`, { withCredentials: true });
  }

  publicConfig() {
    return this.http.get<PublicConfig>(`${API_BASE}/config/public`, { withCredentials: true });
  }

  loadPublicConfig() {
    this.publicConfig().subscribe((config) => {
      this.supportEmail.set(config.support_email);
      this.hdPriceLabel.set(config.hd_price_label);
      this.appName.set(config.app_name);
      this.brandName.set(config.brand_name);
      this.publicSiteUrl.set(config.public_site_url);
      this.publicApiUrl.set(config.public_api_url);
      this.printPackageOptions.set(config.print_package_options ?? []);
      this.photoCleanupEnabled.set(config.photo_cleanup_enabled ?? false);
      this.facePrivacyAvailable.set(config.face_privacy_available ?? false);
      this.maxUploadBytes.set(config.max_upload_bytes ?? null);
    });
  }

  uploadDogPhoto(file: File, maskHumanFaces = false) {
    const body = new FormData();
    body.append('file', file);
    body.append('mask_human_faces', String(maskHumanFaces));
    return this.http.post<UploadResponse>(`${API_BASE}/uploads/dog-photo`, body, { withCredentials: true }).pipe(
      map((upload) => ({
        ...upload,
        prepared_thumbnail_url: upload.prepared_thumbnail_url
          ? this.normalizeBrowserAssetUrl(upload.prepared_thumbnail_url) : null
      }))
    );
  }

  apiBaseUrl() {
    return API_BASE;
  }

  createPreviews(uploadId: string, style: string, presentation: PetPresentation, requestId?: string) {
    return this.http.post<PreviewResponse>(
      `${API_BASE}/previews`,
      { upload_id: uploadId, style, presentation, request_id: requestId },
      { withCredentials: true }
    ).pipe(
      map((preview) => this.normalizePreviewResponse(preview))
    );
  }

  previewRequest(requestId: string) {
    return this.http.get<PreviewResponse>(`${API_BASE}/previews/requests/${requestId}`, { withCredentials: true })
      .pipe(map(preview => this.normalizePreviewResponse(preview)));
  }

  previewSet(previewSetId: string) {
    return this.http.get<PreviewResponse>(`${API_BASE}/previews/${previewSetId}`, { withCredentials: true }).pipe(
      map((preview) => this.normalizePreviewResponse(preview))
    );
  }

  selectPreview(previewImageId: string) {
    return this.http.post<{ preview_image_id: string; status: string }>(
      `${API_BASE}/previews/images/${previewImageId}/select`,
      {},
      { withCredentials: true }
    );
  }

  sharePreview(previewImageId: string) {
    return this.http.post<PreviewShare>(
      `${API_BASE}/previews/images/${previewImageId}/share`,
      {},
      { withCredentials: true }
    ).pipe(
      tap(() => this.analytics.track('PreviewShared'))
    );
  }

  startAuth(email: string) {
    return this.http.post<AuthStartResponse>(`${API_BASE}/auth/start`, { email }, { withCredentials: true }).pipe(
      tap(() => this.analytics.track('AuthCodeRequested'))
    );
  }

  verifyAuth(email: string, code: string) {
    return this.http.post<AuthVerifyResponse>(
      `${API_BASE}/auth/verify`,
      { email, code },
      { withCredentials: true }
    ).pipe(
      tap((response) => {
        this.analytics.track('AuthVerified');
      })
    );
  }

  checkoutHd(previewImageId: string) {
    return this.http.post<CheckoutResponse>(
      `${API_BASE}/checkout/hd`,
      { preview_image_id: previewImageId },
      { headers: this.csrfHeaders(), withCredentials: true }
    ).pipe(
      map((checkout) => this.normalizeCheckoutResponse(checkout)),
      tap((checkout) => {
        this.analytics.track('HdCheckoutCreated', {
          amount_cents: 999,
          currency: 'usd',
          payment_status: checkout.payment_status,
          has_checkout_url: !!checkout.checkout_url,
          price_label: this.hdPriceLabel()
        });
      })
    );
  }

  printShippingRates(previewImageId: string, sku: string, recipient: PrintRecipient) {
    return this.http.post<PrintShippingRatesResponse>(
      `${API_BASE}/checkout/print/shipping-rates`,
      { preview_image_id: previewImageId, sku, recipient },
      { headers: this.csrfHeaders(), withCredentials: true }
    );
  }

  checkoutPrint(orderId: string, sku: string, context: PrintCheckoutContext = {}, priceLabel?: string) {
    return this.http.post<CheckoutResponse>(
      `${API_BASE}/checkout/print`,
      {
        order_id: orderId,
        sku,
        ...(context.recipient ? { recipient: context.recipient } : {}),
        ...(context.shippingRate ? { shipping_rate: { id: context.shippingRate.id } } : {}),
        ...(context.sessionId ? { session_id: context.sessionId } : {}),
        ...(context.accessToken ? { access_token: context.accessToken } : {})
      },
      { headers: this.csrfHeaders(), withCredentials: true }
    ).pipe(
      map((checkout) => this.normalizeCheckoutResponse(checkout)),
      tap((checkout) => {
        this.analytics.track('PrintCheckoutCreated', {
          amount_cents: this.amountCents(priceLabel),
          currency: 'usd',
          product_type: 'print_poster',
          sku,
          price_label: priceLabel,
          payment_status: checkout.payment_status,
          has_checkout_url: !!checkout.checkout_url
        });
      })
    );
  }

  checkoutPrintPackage(previewImageId: string, sku: string) {
    const option = this.printPackageOptions().find((candidate) => candidate.sku === sku);
    return this.http.post<CheckoutResponse>(
      `${API_BASE}/checkout/print`,
      { preview_image_id: previewImageId, sku },
      { headers: this.csrfHeaders(), withCredentials: true }
    ).pipe(
      map((checkout) => this.normalizeCheckoutResponse(checkout)),
      tap((checkout) => {
        this.analytics.track('PrintPackageCheckoutCreated', {
          amount_cents: this.amountCents(option?.charged_price_label),
          currency: 'usd',
          product_type: 'print_package',
          sku,
          price_label: option?.charged_price_label,
          payment_status: checkout.payment_status,
          has_checkout_url: !!checkout.checkout_url
        });
      })
    );
  }

  retryOrderCheckout(orderId: string) {
    return this.http.post<CheckoutResponse>(
      `${API_BASE}/orders/${orderId}/retry-checkout`,
      {},
      { headers: this.csrfHeaders(), withCredentials: true }
    ).pipe(
      map((checkout) => this.normalizeCheckoutResponse(checkout)),
      tap((checkout) => {
        this.analytics.track('OrderCheckoutRetried', {
          payment_status: checkout.payment_status,
          has_checkout_url: !!checkout.checkout_url
        });
      })
    );
  }

  resumeOrderRender(orderId: string) {
    return this.http.post<OrderOut>(
      `${API_BASE}/orders/${orderId}/resume-render`,
      {},
      { headers: this.csrfHeaders(), withCredentials: true }
    ).pipe(
      map((order) => this.normalizeOrder(order)),
      tap((order) => {
        this.analytics.track('OrderRenderResumed', {
          payment_status: order.payment_status,
          render_status: order.render_status
        });
      })
    );
  }

  removeOrder(orderId: string) {
    return this.http.delete<void>(
      `${API_BASE}/orders/${orderId}`,
      { headers: this.csrfHeaders(), withCredentials: true }
    );
  }

  order(orderId: string, stripeSessionId?: string | null, accessToken?: string | null) {
    let params = new HttpParams();
    if (stripeSessionId) {
      params = params.set('session_id', stripeSessionId);
    }
    if (accessToken) {
      params = params.set('access_token', accessToken);
    }
    return this.http.get<OrderOut>(`${API_BASE}/orders/${orderId}`, { params, withCredentials: true }).pipe(
      map((order) => this.normalizeOrder(order))
    );
  }

  finalShareFile(orderId: string, stripeSessionId?: string | null, accessToken?: string | null) {
    let params = new HttpParams();
    if (stripeSessionId) {
      params = params.set('session_id', stripeSessionId);
    }
    if (accessToken) {
      params = params.set('access_token', accessToken);
    }
    return this.http.get(`${API_BASE}/orders/${orderId}/final/share-file`, {
      params,
      responseType: 'blob',
      withCredentials: true
    });
  }

  galleryDownloadZipUrl() {
    return `${API_BASE}/gallery/downloads.zip`;
  }

  gallery() {
    return this.http.get<GalleryItem[]>(`${API_BASE}/gallery`, { withCredentials: true }).pipe(
      map((items) => items.map((item) => this.normalizeGalleryItem(item)))
    );
  }

  metrics() {
    return this.http.get<Record<string, number>>(`${API_BASE}/admin/metrics`, { withCredentials: true });
  }

  sendSupportRequest(request: SupportRequest) {
    return this.http.post<SupportRequestResponse>(`${API_BASE}/support/requests`, request, { withCredentials: true }).pipe(
      tap((response) => {
        this.analytics.track('SupportRequestSent', {
          topic: request.topic,
          has_order_context: !!request.order_id,
          status: response.status
        });
      })
    );
  }

  rememberCsrf(token: string) {
    localStorage.setItem('csrfToken', token);
    this.csrfToken.set(token);
  }

  private csrfHeaders(): HttpHeaders {
    const token = this.csrfToken() || this.cookieValue('dps_csrf');
    return token ? new HttpHeaders({ 'x-csrf-token': token }) : new HttpHeaders();
  }

  private cookieValue(name: string): string | null {
    const match = document.cookie.match(new RegExp(`(?:^|; )${name}=([^;]*)`));
    return match ? decodeURIComponent(match[1]) : null;
  }

  private normalizePreviewResponse(preview: PreviewResponse): PreviewResponse {
    return {
      ...preview,
      images: preview.images.map((image) => ({
        ...image,
        image_url: this.normalizeBrowserAssetUrl(image.image_url)
      }))
    };
  }

  private normalizeGalleryItem(item: GalleryItem): GalleryItem {
    return {
      ...item,
      preview_image_url: this.normalizeBrowserAssetUrl(item.preview_image_url),
      gallery_thumbnail_url: item.gallery_thumbnail_url
        ? this.normalizeBrowserAssetUrl(item.gallery_thumbnail_url)
        : item.gallery_thumbnail_url,
      order: this.normalizeOrder(item.order)
    };
  }

  private normalizeCheckoutResponse(checkout: CheckoutResponse): CheckoutResponse {
    return {
      ...checkout,
      checkout_url: this.normalizeLocalApiUrl(checkout.checkout_url, '/api/checkout/')
    };
  }

  private normalizeOrder(order: OrderOut): OrderOut {
    return {
      ...order,
      preview_image_url: order.preview_image_url
        ? this.normalizeBrowserAssetUrl(order.preview_image_url)
        : order.preview_image_url,
      final_render: order.final_render
        ? {
          ...order.final_render,
          image_url: this.normalizeBrowserAssetUrl(order.final_render.image_url)
        }
        : order.final_render,
      print_orders: order.print_orders?.map((printOrder) => ({
        ...printOrder,
        print_proof_url: printOrder.print_proof_url
          ? this.normalizeBrowserAssetUrl(printOrder.print_proof_url)
          : printOrder.print_proof_url
      }))
    };
  }

  private normalizeBrowserAssetUrl(url: string): string {
    return this.stableBrowserAssetUrl(this.normalizeLocalApiUrl(url, '/api/files/'));
  }

  private normalizeLocalApiUrl(url: string, pathPrefix: string): string {
    try {
      const parsed = new URL(url, window.location.origin);
      const isLocalApiHost = ['localhost', '127.0.0.1', '0.0.0.0'].includes(parsed.hostname);
      if (isLocalApiHost && parsed.pathname.startsWith(pathPrefix)) {
        return `${parsed.pathname}${parsed.search}${parsed.hash}`;
      }
    } catch {
      return url;
    }
    return url;
  }

  refreshAssetOnce(url: string): boolean {
    return this.browserAssetUrlCache.refreshOnce(url);
  }

  finalDownloadUrl(order: OrderOut, sessionId?: string | null, accessToken?: string | null) {
    const current = order.final_render?.image_url;
    if (current && assetValidBeyondMargin(current)) return of(current);
    return this.order(order.id, sessionId, accessToken).pipe(map(fresh => fresh.final_render?.image_url ?? null));
  }

  private stableBrowserAssetUrl(url: string): string {
    return this.browserAssetUrlCache.resolve(url);
  }

  private amountCents(priceLabel?: string): number | null {
    if (!priceLabel) {
      return null;
    }
    const amount = Number(priceLabel.replace(/[^0-9.]/g, ''));
    return Number.isFinite(amount) ? Math.round(amount * 100) : null;
  }
}
