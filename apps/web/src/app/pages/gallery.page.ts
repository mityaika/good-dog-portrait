import { NgFor, NgIf } from '@angular/common';
import { Component, OnInit, computed, signal } from '@angular/core';
import { EmailVerificationComponent } from '../email-verification.component';
import { Router } from '@angular/router';
import { catchError, map, of } from 'rxjs';
import { CheckoutResponse, GalleryItem, PrintOptionOut, PrintOrderOut, SupportTopic } from '../models';
import { ApiService } from '../services/api.service';
import { PaidImageShareService } from '../services/paid-image-share.service';
import { SupportService } from '../services/support.service';

@Component({
  selector: 'app-gallery-page',
  standalone: true,
  imports: [EmailVerificationComponent, NgFor, NgIf],
  template: `
    <main data-private class="gallery-page">
      <section class="section-heading">
        <h1>Account gallery</h1>
        <p>Past previews, orders, and downloads.</p>
      </section>
      <p class="error" *ngIf="errorMessage()">{{ errorMessage() }}</p>
      <section class="empty-state gallery-login" *ngIf="authNeeded(); else galleryContent">
        <h2>Sign in to view your portraits</h2>
        <p>Use the email from Stripe Checkout to access purchased portraits and downloads.</p>
        <app-email-verification verifiedLabel="Open gallery" (verified)="galleryVerified()" />
      </section>
      <ng-template #galleryContent>
        <div class="gallery-toolbar" *ngIf="renderedDownloadCount() > 1">
          <span>{{ renderedDownloadCount() }} HD portraits ready</span>
          <a class="button-link primary" [href]="galleryDownloadZipUrl()">Download all</a>
        </div>
        <div class="preview-grid" *ngIf="items().length; else empty">
          <article class="preview-card" *ngFor="let item of items(); trackBy: trackGalleryItem">
            <ng-container *ngIf="galleryImageUrl(item) as imageUrl; else galleryImageState">
              <img
                [src]="imageUrl"
                [alt]="galleryImageAlt(item)"
                (error)="markImageUnavailable(imageUrl)"
              >
            </ng-container>
            <ng-template #galleryImageState>
              <div class="preview-placeholder-visual gallery-status-visual">
                <span>{{ galleryImagePlaceholderLabel(item) }}</span>
              </div>
            </ng-template>
            <div class="order-meta">
              <strong>{{ item.style_name || styleTitleFallback(item.style_key) }}</strong>
              <span>{{ item.order.payment_status }} · {{ item.order.render_status }}</span>
            </div>
            <p class="gallery-card-note" *ngIf="item.gallery_image_kind === 'support_needed'">
              This portrait needs manual review. Contact support and we will fix it.
            </p>
            <p class="gallery-card-note" *ngIf="item.can_complete_payment && item.order.payment_status === 'pending'">
              Checkout is still open. Resume it to unlock the HD portrait, or remove this item.
            </p>
            <p class="gallery-card-note" *ngIf="item.gallery_image_kind === 'payment_failed'">
              Payment did not complete. You can retry checkout or remove this item.
            </p>
            <p class="gallery-card-note" *ngIf="item.can_resume_render">
              Payment is settled, but the HD render did not finish. Restart it here.
            </p>
            <p
              class="gallery-card-note"
              *ngIf="item.gallery_image_kind === 'pending' && item.order.payment_status === 'paid' && !item.can_resume_render"
            >
              Preview shown while the clean portrait file is being prepared.
            </p>
            <div class="gallery-card-actions" *ngIf="item.can_complete_payment || item.can_retry_payment || item.can_resume_render || item.can_remove">
              <button
                type="button"
                class="primary"
                *ngIf="item.can_complete_payment"
                [disabled]="busyOrderId() === item.order.id"
                (click)="completePayment(item)"
              >
                Resume checkout
              </button>
              <button
                type="button"
                class="primary"
                *ngIf="item.can_retry_payment"
                [disabled]="busyOrderId() === item.order.id"
                (click)="retryPayment(item)"
              >
                Retry payment
              </button>
              <button
                type="button"
                class="primary"
                *ngIf="item.can_resume_render"
                [disabled]="busyOrderId() === item.order.id"
                (click)="resumeRender(item)"
              >
                Finish HD render
              </button>
              <button
                type="button"
                class="secondary"
                *ngIf="item.can_remove"
                [disabled]="busyOrderId() === item.order.id"
                (click)="removeFromGallery(item)"
              >
                Remove from gallery
              </button>
            </div>
            <div class="gallery-card-actions final-actions" *ngIf="item.order.final_render">
              <a class="button-link primary" [href]="item.order.final_render.image_url" (click)="downloadFinal($event, item)">Download</a>
              <button
                type="button"
                class="secondary"
                [disabled]="!!sharingOrderId()"
                (click)="shareFinalImage(item)"
              >
                {{ sharingOrderId() === item.order.id ? 'Sharing' : 'Share' }}
              </button>
            </div>
            <div class="print-inline" *ngIf="item.order.final_render && item.order.print_options?.length && !item.order.print_orders?.length">
              <p class="gallery-card-note">Paper prints available for this portrait.</p>
              <div class="print-option-grid compact">
                <button
                  type="button"
                  class="print-option-card compact"
                  *ngFor="let option of item.order.print_options"
                  [attr.aria-label]="'Order ' + option.size_label + ' print for ' + option.charged_price_label"
                  [disabled]="!!busyPrintKey()"
                  (click)="startPrintCheckout(item, option)"
                >
                  <strong>{{ busyPrintKey() === printButtonKey(item, option) ? 'Opening' : option.size_label }}</strong>
                  <span class="print-price-row compact">
                    <b>{{ option.charged_price_label }}</b>
                  </span>
                </button>
              </div>
            </div>
            <div class="print-status-list compact" *ngIf="item.order.print_orders?.length">
              <article class="print-status-card compact" *ngFor="let printOrder of item.order.print_orders; trackBy: trackPrintOrder">
                <div class="print-status-topline">
                  <strong>{{ printOrder.size_label }}</strong>
                  <span>{{ printStatusLabel(printOrder) }}</span>
                </div>
                <p>{{ printStatusMessage(printOrder) }}</p>
              </article>
            </div>
            <p class="gallery-card-note status-note" *ngIf="shareStatus()?.orderId === item.order.id">
              {{ shareStatus()?.message }}
            </p>
          </article>
        </div>
      </ng-template>
      <ng-template #empty>
        <section class="empty-state">
          <h2>No orders yet</h2>
          <p>Your unlocked portraits will appear here after checkout.</p>
        </section>
      </ng-template>
      <p class="support-note">
        Need help with your portrait?
        <button type="button" class="link-button" (click)="openSupport('order_help')">Contact support</button>.
        Each portrait is custom-made and is not refundable once production begins, except where required by law. If there is a clear issue with your portrait or print order, we will review it for a corrected remake or other required remedy.
      </p>
    </main>
  `
})
export class GalleryPageComponent implements OnInit {
  items = signal<GalleryItem[]>([]);
  authNeeded = signal(false);
  errorMessage = signal('');
  busyOrderId = signal<string | null>(null);
  busyPrintKey = signal<string | null>(null);
  sharingOrderId = signal<string | null>(null);
  shareStatus = signal<{ orderId: string; message: string } | null>(null);
  unavailableImageUrls = signal<Record<string, true>>({});
  renderedDownloadCount = computed(() => this.items().filter((item) => !!item.order.final_render).length);

  constructor(
    private readonly api: ApiService,
    private readonly router: Router,
    private readonly paidImageShare: PaidImageShareService,
    private readonly support: SupportService
  ) {}

  ngOnInit() {
    this.loadGallery();
  }

  protected openSupport(topic: SupportTopic = 'other') {
    this.support.open({ topic });
  }

  protected galleryDownloadZipUrl() {
    return this.api.galleryDownloadZipUrl();
  }

  protected galleryImageUrl(item: GalleryItem) {
    const url = this.galleryPreferredImageUrl(item);
    return url && !this.imageUnavailable(url) ? url : null;
  }

  protected galleryImagePlaceholderLabel(item: GalleryItem) {
    const url = this.galleryPreferredImageUrl(item);
    if (url && this.imageUnavailable(url)) {
      return 'Image unavailable locally';
    }
    return this.galleryStatusLabel(item);
  }

  protected trackGalleryItem(_index: number, item: GalleryItem) {
    return item.order.id;
  }

  protected trackPrintOrder(_index: number, printOrder: PrintOrderOut) {
    return printOrder.id;
  }

  protected printButtonKey(item: GalleryItem, option: PrintOptionOut) {
    return `${item.order.id}:${option.sku}`;
  }

  protected markImageUnavailable(url: string) {
    this.unavailableImageUrls.update((urls) => ({ ...urls, [url]: true }));
    if (this.api.refreshAssetOnce(url)) this.loadGallery();
  }

  protected downloadFinal(event: MouseEvent, item: GalleryItem) {
    event.preventDefault();
    this.api.finalDownloadUrl(item.order).subscribe({
      next: url => { if (url) window.location.assign(url); },
      error: () => this.errorMessage.set('Could not refresh the download. Please try again.')
    });
  }

  private galleryPreferredImageUrl(item: GalleryItem) {
    if (item.gallery_thumbnail_url) {
      return item.gallery_thumbnail_url;
    }
    return item.gallery_image_kind === 'support_needed' ? null : item.preview_image_url;
  }

  private imageUnavailable(url: string) {
    return !!this.unavailableImageUrls()[url];
  }

  protected galleryImageAlt(item: GalleryItem) {
    if (item.gallery_image_kind === 'final_thumbnail') {
      return 'Purchased unwatermarked dog portrait';
    }
    if (item.gallery_image_kind === 'payment_failed') {
      return 'Watermarked preview for failed payment order';
    }
    return item.order.payment_status === 'paid'
      ? 'Watermarked preview while clean portrait file is preparing'
      : 'Dog portrait preview';
  }

  protected galleryStatusLabel(item: GalleryItem) {
    if (item.can_complete_payment) {
      return 'Checkout open';
    }
    if (item.gallery_image_kind === 'payment_failed') {
      return 'Payment failed';
    }
    if (item.can_resume_render) {
      return 'Render stalled';
    }
    return item.gallery_image_kind === 'support_needed' ? 'Needs review' : 'Preparing portrait';
  }

  protected styleTitleFallback(styleKey: string) {
    return styleKey
      .split('_')
      .filter(Boolean)
      .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
      .join(' ');
  }

  protected retryPayment(item: GalleryItem) {
    this.errorMessage.set('');
    this.busyOrderId.set(item.order.id);
    this.api.retryOrderCheckout(item.order.id).pipe(
      catchError((error) => {
        this.busyOrderId.set(null);
        this.errorMessage.set(this.errorText(error, 'Could not restart checkout.'));
        return of(null);
      })
    ).subscribe((checkout) => {
      this.busyOrderId.set(null);
      if (!checkout) {
        return;
      }
      this.finishCheckout(checkout);
    });
  }

  protected completePayment(item: GalleryItem) {
    if (!item.order.checkout_url) {
      this.errorMessage.set('This checkout session is no longer available. Start payment again.');
      return;
    }
    this.finishCheckout({ order_id: item.order.id, checkout_url: item.order.checkout_url, payment_status: item.order.payment_status });
  }

  protected resumeRender(item: GalleryItem) {
    this.errorMessage.set('');
    this.busyOrderId.set(item.order.id);
    this.api.resumeOrderRender(item.order.id).pipe(
      catchError((error) => {
        this.busyOrderId.set(null);
        this.errorMessage.set(this.errorText(error, 'Could not restart the HD render.'));
        return of(null);
      })
    ).subscribe((order) => {
      this.busyOrderId.set(null);
      if (!order) {
        return;
      }
      this.items.set(this.items().map((galleryItem) => galleryItem.order.id === item.order.id ? {
        ...galleryItem,
        order,
        can_resume_render: false
      } : galleryItem));
    });
  }

  protected removeFromGallery(item: GalleryItem) {
    this.errorMessage.set('');
    this.busyOrderId.set(item.order.id);
    this.api.removeOrder(item.order.id).pipe(
      map(() => true),
      catchError((error) => {
        this.busyOrderId.set(null);
        this.errorMessage.set(this.errorText(error, 'Could not remove this item.'));
        return of(false);
      })
    ).subscribe((removed) => {
      this.busyOrderId.set(null);
      if (!removed) {
        return;
      }
      this.items.set(this.items().filter((galleryItem) => galleryItem.order.id !== item.order.id));
    });
  }

  protected shareFinalImage(item: GalleryItem) {
    if (!item.order.final_render || this.sharingOrderId()) {
      return;
    }
    this.shareStatus.set(null);
    this.sharingOrderId.set(item.order.id);
    this.api.finalShareFile(item.order.id).pipe(
      catchError((error) => {
        this.sharingOrderId.set(null);
        this.shareStatus.set({
          orderId: item.order.id,
          message: this.errorText(error, 'Could not prepare this portrait for sharing. Use Download, then share from your device.')
        });
        return of(null);
      })
    ).subscribe((blob) => {
      if (!blob) {
        return;
      }
      this.paidImageShare.share(blob, item.order.id, item.order.final_render?.format).then((message) => {
        if (message) {
          this.shareStatus.set({ orderId: item.order.id, message });
        }
        this.sharingOrderId.set(null);
      });
    });
  }

  protected startPrintCheckout(item: GalleryItem, option: PrintOptionOut) {
    if (this.busyPrintKey()) {
      return;
    }
    this.errorMessage.set('');
    this.busyPrintKey.set(this.printButtonKey(item, option));
    this.api.checkoutPrint(item.order.id, option.sku, {}, option.charged_price_label).pipe(
      catchError((error) => {
        this.busyPrintKey.set(null);
        this.errorMessage.set(this.errorText(error, 'Could not start print checkout.'));
        return of(null);
      })
    ).subscribe((checkout) => {
      this.busyPrintKey.set(null);
      if (!checkout) {
        return;
      }
      this.finishCheckout(checkout);
    });
  }

  protected printStatusLabel(printOrder: PrintOrderOut) {
    if (printOrder.status === 'shipped') {
      return 'Shipped';
    }
    if (printOrder.status === 'failed') {
      return 'Needs support';
    }
    if (printOrder.status === 'on_hold') {
      return 'On hold';
    }
    if (printOrder.status === 'draft') {
      return 'Reviewing print';
    }
    if (printOrder.status === 'in_production') {
      return 'In production';
    }
    if (printOrder.payment_status === 'pending') {
      return 'Payment pending';
    }
    return 'Preparing print';
  }

  protected printStatusMessage(printOrder: PrintOrderOut) {
    if (printOrder.provider_error_message) {
      return printOrder.provider_error_message;
    }
    if (printOrder.tracking_url) {
      return 'Poster shipped.';
    }
    if (printOrder.status === 'draft') {
      return this.printDeliveryCopy(printOrder, `${printOrder.size_label} print order received.`);
    }
    if (printOrder.status === 'submitted' || printOrder.status === 'in_production') {
      return 'Sent to production.';
    }
    if (printOrder.status === 'on_hold') {
      return 'Waiting for manual review.';
    }
    if (printOrder.status === 'failed') {
      return 'Print order failed. Contact support.';
    }
    return this.printDeliveryCopy(printOrder, 'Preparing print file.');
  }

  protected printDeliveryCopy(printOrder: PrintOrderOut, fallback: string) {
    const shipping = printOrder.shipping_delivery_label;
    if (!shipping) {
      return fallback;
    }
    const method = printOrder.shipping_method_name;
    const shippingCopy = method
      ? `${method}${/shipping/i.test(method) ? '' : ' shipping'}`
      : 'Free shipping';
    return `${fallback} ${shippingCopy}: ${shipping}.`;
  }

  protected galleryVerified() {
    this.authNeeded.set(false);
    this.errorMessage.set('');
    this.loadGallery();
  }

  private loadGallery() {
    this.api.gallery().pipe(
      catchError((error) => {
        if (error?.status === 401 || error?.status === 403) {
          this.authNeeded.set(true);
          return of([]);
        }
        this.errorMessage.set(this.errorText(error, 'Could not load gallery.'));
        return of([]);
      })
    ).subscribe((items) => this.items.set(items));
  }

  private finishCheckout(checkout: CheckoutResponse) {
    const checkoutUrl = checkout.checkout_url;
    if (checkoutUrl) {
      try {
        const parsed = new URL(checkoutUrl, window.location.origin);
        if (parsed.pathname.startsWith('/order-success/')) {
          this.router.navigateByUrl(`${parsed.pathname}${parsed.search}${parsed.hash}`);
          return;
        }
      } catch {
        // Fall through to the relative order-success route below.
      }
      if (checkoutUrl.startsWith('http') || checkoutUrl.startsWith('/')) {
        window.location.href = checkoutUrl;
        return;
      }
    }
    this.router.navigateByUrl(`/order-success/${checkout.order_id}`);
  }

  private errorText(error: unknown, fallback: string) {
    const detail = (error as { error?: { detail?: unknown } })?.error?.detail;
    return typeof detail === 'string' ? detail : fallback;
  }
}
