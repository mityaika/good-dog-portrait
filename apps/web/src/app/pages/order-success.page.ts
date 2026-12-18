import { NgFor, NgIf } from '@angular/common';
import { Component, OnDestroy, OnInit, signal } from '@angular/core';
import { ActivatedRoute, RouterLink } from '@angular/router';
import { CheckoutResponse, OrderOut, PrintOptionOut, PrintOrderOut, SupportTopic } from '../models';
import { ApiService } from '../services/api.service';
import { PaidImageShareService } from '../services/paid-image-share.service';
import { SupportService } from '../services/support.service';

@Component({
  selector: 'app-order-success-page',
  standalone: true,
  imports: [NgFor, NgIf, RouterLink],
  template: `
    <main data-private class="narrow-page">
      <section class="success-panel">
        <p class="eyebrow">{{ statusEyebrow() }}</p>
        <h1>{{ title() }}</h1>
        <p class="order-price-summary" *ngIf="order()?.product_type === 'digital' && order()?.payment_status === 'paid'">
          HD Digital · {{ hdPriceLabel() }}
        </p>
        <div class="order-progress studio-progress" *ngIf="isRenderPending()">
          <figure class="studio-progress-preview" *ngIf="order()?.preview_image_url">
            <img [src]="order()?.preview_image_url" (error)="refreshFailedImage(order()?.preview_image_url)" alt="Selected preview while clean portrait file is prepared">
            <figcaption>Selected portrait</figcaption>
          </figure>
          <div class="studio-progress-copy">
            <strong>{{ progressKicker() }}</strong>
            <p>{{ progressMessage() }}</p>
            <ol class="studio-wait-list" aria-label="Order progress">
              <li [class.done]="order()?.payment_status === 'paid'" [class.active]="order()?.payment_status !== 'paid'">
                Confirm payment
              </li>
              <li [class.active]="order()?.payment_status === 'paid'">
                Prepare clean portrait file
              </li>
              <li>Email clean download link</li>
            </ol>
          </div>
        </div>
        <p class="render-email-note" *ngIf="showRenderEmailNote()">
          We’ll email the clean HD link to the address from Stripe Checkout. The selected preview guides the high-quality HD and print render.
        </p>
        <p class="error" *ngIf="errorMessage()">{{ errorMessage() }}</p>
        <p class="status" *ngIf="shareMessage()">{{ shareMessage() }}</p>
        <img
          *ngIf="order()?.final_render"
          class="success-portrait"
          [src]="order()?.final_render?.image_url" (error)="refreshFailedImage(order()?.final_render?.image_url)"
          alt="Unwatermarked HD dog portrait"
        >
        <div class="order-actions" [class.ready-actions]="order()?.final_render">
          <a *ngIf="order()?.final_render" class="primary button-link download-primary" [href]="order()?.final_render?.image_url" (click)="downloadFinal($event)">Download HD portrait</a>
          <div class="secondary-action-row" *ngIf="order()?.final_render; else galleryOnlyAction">
            <button
              type="button"
              class="secondary"
              [disabled]="sharing()"
              (click)="shareFinalImage()"
            >
              {{ sharing() ? 'Sharing' : 'Share' }}
            </button>
            <a routerLink="/gallery" class="button-link">Open gallery</a>
          </div>
          <ng-template #galleryOnlyAction>
            <a routerLink="/gallery" class="button-link">Open gallery</a>
          </ng-template>
        </div>
        <section class="print-upsell" *ngIf="showPrintSection()">
          <div class="print-upsell-header">
            <div>
              <p class="eyebrow">Printed poster</p>
              <h2>{{ printSectionTitle() }}</h2>
              <p>{{ printSectionSubtitle() }}</p>
            </div>
          </div>
          <p class="print-flow-note">
            We email status updates to the checkout address. This page and My Gallery also show review, production, and shipping updates.
          </p>
          <div class="print-option-grid" *ngIf="order()?.print_options?.length && !order()?.print_orders?.length">
            <button
              type="button"
              class="print-option-card"
              *ngFor="let option of order()?.print_options"
              [attr.aria-label]="'Order ' + option.size_label + ' print for ' + option.charged_price_label"
              [disabled]="busyPrintSku() === option.sku"
              (click)="startPrintCheckout(option)"
            >
              <strong>{{ option.size_label }}</strong>
              <span class="print-price-row">
                <b>{{ option.charged_price_label }}</b>
              </span>
              <small>{{ busyPrintSku() === option.sku ? 'Opening checkout...' : 'Matte paper poster' }}</small>
            </button>
          </div>
          <div class="print-status-list" *ngIf="order()?.print_orders?.length">
            <article class="print-status-card" *ngFor="let printOrder of order()?.print_orders; trackBy: trackPrintOrder">
              <div class="print-status-topline">
                <strong>{{ printOrder.title }} {{ printOrder.size_label }}</strong>
                <span>{{ printStatusLabel(printOrder) }}</span>
              </div>
              <p>{{ printStatusMessage(printOrder) }}</p>
              <figure class="print-proof" *ngIf="printOrder.print_proof_url">
                <div class="print-proof-frame" *ngIf="printProofDisplayUrl(printOrder) as proofUrl">
                  <img
                    [src]="proofUrl"
                    [alt]="'Print proof for ' + printOrder.size_label"
                    [class.loaded]="printProofLoaded(printOrder)"
                    (load)="markPrintProofLoaded(printOrder, proofUrl)" (error)="refreshFailedImage(proofUrl)"
                  >
                  <span *ngIf="!printProofLoaded(printOrder)">Preparing proof</span>
                </div>
                <figcaption>{{ printProofCaption(printOrder) }}</figcaption>
              </figure>
              <a *ngIf="printOrder.tracking_url" class="button-link secondary" [href]="printOrder.tracking_url" target="_blank" rel="noreferrer">
                Track shipment
              </a>
            </article>
          </div>
        </section>
        <p class="support-note">
          Need help with your portrait?
          <button type="button" class="link-button" (click)="openSupport('order_help')">Contact support</button>.
          Each portrait is custom-made and is not refundable once production begins, except where required by law. If there is a clear issue with your portrait or print order, we will review it for a corrected remake or other required remedy.
        </p>
      </section>
    </main>
  `
})
export class OrderSuccessPageComponent implements OnDestroy, OnInit {
  order = signal<OrderOut | null>(null);
  message = signal('Preparing your selected portrait...');
  errorMessage = signal('');
  accessRequired = signal(false);
  shareMessage = signal('');
  sharing = signal(false);
  busyPrintSku = signal<string | null>(null);
  loadedPrintProofUrls = signal<Record<string, string>>({});
  private readonly progressMessages = [
    'Preparing your selected portrait...',
    'Cleaning the preview watermark...',
    'Checking the portrait file...',
    'Finishing the clean HD file...',
    'Preparing your email link...'
  ];
  private orderId: string | null = null;
  private stripeSessionId: string | null = null;
  private accessToken: string | null = null;
  private pollTimer: ReturnType<typeof setTimeout> | null = null;
  private progressTimer: ReturnType<typeof setInterval> | null = null;
  private startedAt = 0;
  private readonly slowRenderWarningAfterMs = 360_000;

  constructor(
    private readonly api: ApiService,
    private readonly route: ActivatedRoute,
    private readonly paidImageShare: PaidImageShareService,
    private readonly support: SupportService
  ) {}

  ngOnInit() {
    this.orderId = this.route.snapshot.paramMap.get('id');
    this.stripeSessionId = this.route.snapshot.queryParamMap.get('session_id');
    this.accessToken = this.route.snapshot.queryParamMap.get('access_token');
    if (this.orderId) {
      this.startedAt = Date.now();
      this.startProgressMessages();
      this.loadOrder();
    }
  }

  ngOnDestroy() {
    this.clearPoll();
    this.stopProgressMessages();
  }

  protected refreshFailedImage(url: string | null | undefined) {
    if (url && this.api.refreshAssetOnce(url)) this.loadOrder();
  }

  protected downloadFinal(event: MouseEvent) {
    event.preventDefault();
    const order = this.order();
    if (!order) return;
    this.api.finalDownloadUrl(order, this.stripeSessionId, this.accessToken).subscribe({
      next: url => { if (url) window.location.assign(url); },
      error: () => this.errorMessage.set('Could not refresh the download. Please try again.')
    });
  }

  private loadOrder() {
    if (!this.orderId) {
      return;
    }
    this.api.order(this.orderId, this.stripeSessionId, this.accessToken).subscribe({
      next: (order) => {
        this.order.set(order);
        this.accessRequired.set(false);
        this.errorMessage.set('');
        this.shareMessage.set('');
        if (order.payment_status === 'failed') {
          this.clearPoll();
          this.stopProgressMessages();
          this.message.set('');
          this.errorMessage.set('Your payment was not completed. Please try checkout again or contact support.');
          return;
        }
        if (order.render_status === 'rendered' && order.final_render) {
          if (!this.hasActivePrintWorkflow(order)) {
            this.clearPoll();
            this.stopProgressMessages();
            this.message.set('');
          } else {
            this.schedulePoll();
          }
          return;
        }
        if (order.render_status === 'rendered' && !order.final_render) {
          this.clearPoll();
          this.stopProgressMessages();
          this.message.set('');
          this.errorMessage.set('This portrait needs manual review. Contact support and we will fix it.');
          return;
        }
        if (order.render_status === 'failed') {
          this.clearPoll();
          this.stopProgressMessages();
          this.message.set('');
          this.errorMessage.set('The HD portrait could not be finished. Please try another checkout or contact support.');
          return;
        }
        this.schedulePoll();
      },
      error: (error) => {
        if (error?.status === 401 || error?.status === 403) {
          this.accessRequired.set(true);
          this.clearPoll();
          this.stopProgressMessages();
          this.message.set('');
          this.errorMessage.set('This order link needs secure access. Use the latest email link or open My Gallery.');
          return;
        }
        this.errorMessage.set('Could not refresh the order yet. We will keep trying.');
        this.schedulePoll();
      }
    });
  }

  private schedulePoll() {
    this.clearPoll();
    const elapsed = Date.now() - this.startedAt;
    if (elapsed > this.slowRenderWarningAfterMs) {
      this.errorMessage.set('The HD portrait is taking longer than expected. We are still checking for the finished file.');
    }
    this.pollTimer = setTimeout(() => this.loadOrder(), elapsed < 60_000 ? 2_000 : elapsed < this.slowRenderWarningAfterMs ? 5_000 : 10_000);
  }

  private clearPoll() {
    if (this.pollTimer) {
      clearTimeout(this.pollTimer);
      this.pollTimer = null;
    }
  }

  private startProgressMessages() {
    this.stopProgressMessages();
    let index = 0;
    this.message.set(this.progressMessages[index]);
    this.progressTimer = setInterval(() => {
      index = (index + 1) % this.progressMessages.length;
      this.message.set(this.progressMessages[index]);
    }, 3600);
  }

  private stopProgressMessages() {
    if (this.progressTimer) {
      clearInterval(this.progressTimer);
      this.progressTimer = null;
    }
  }

  protected title() {
    if (this.accessRequired()) {
      return 'Secure access required.';
    }
    if (this.order()?.payment_status === 'failed') {
      return 'Payment could not be completed.';
    }
    if (this.order()?.payment_status !== 'paid') {
      return 'Confirming your payment.';
    }
    if (this.order()?.render_status === 'rendered' && !this.order()?.final_render) {
      return 'This portrait needs review.';
    }
    if (this.order()?.render_status === 'rendered') {
      return 'Your HD portrait is ready.';
    }
    if (this.order()?.render_status === 'failed') {
      return 'We could not finish the HD portrait.';
    }
    return 'Preparing your clean portrait file.';
  }

  protected statusEyebrow() {
    if (this.accessRequired()) {
      return 'Secure access';
    }
    if (this.order()?.payment_status === 'failed') {
      return 'Payment failed';
    }
    if (this.order()?.payment_status !== 'paid') {
      return 'Secure checkout';
    }
    return 'Order confirmed';
  }

  protected hdPriceLabel() {
    return this.api.hdPriceLabel();
  }

  protected isRenderPending() {
    if (this.accessRequired()) {
      return false;
    }
    if (this.order()?.payment_status === 'failed') {
      return false;
    }
    if (this.order()?.render_status === 'rendered' && !this.order()?.final_render) {
      return false;
    }
    const status = this.order()?.render_status;
    return status !== 'rendered' && status !== 'failed';
  }

  protected progressMessage() {
    if (this.order()?.payment_status !== 'paid') {
      return 'Waiting for secure payment confirmation...';
    }
    return this.message();
  }

  protected progressKicker() {
    return this.order()?.payment_status === 'paid' ? 'Studio in progress' : 'Secure checkout';
  }

  protected showRenderEmailNote() {
    return this.order()?.payment_status === 'paid' && this.isRenderPending();
  }

  protected showPrintSection() {
    const order = this.order();
    return !!order && (
      (!!order.final_render && (order.print_options?.length ?? 0) > 0)
      || (order.print_orders?.length ?? 0) > 0
    );
  }

  protected printSectionTitle() {
    return (this.order()?.print_orders?.length ?? 0) > 0 ? 'Paper print order' : 'Order a paper print';
  }

  protected printSectionSubtitle() {
    return (this.order()?.print_orders?.length ?? 0) > 0
      ? 'Your poster includes the clean HD download. We will email updates as it moves through review and shipping.'
      : 'Choose a matte paper size for your finished portrait.';
  }

  protected shareFinalImage() {
    const order = this.order();
    if (!order?.final_render || this.sharing()) {
      return;
    }
    this.shareMessage.set('');
    this.sharing.set(true);
    this.api.finalShareFile(order.id, this.stripeSessionId, this.accessToken).subscribe({
      next: (blob) => {
        this.paidImageShare.share(blob, order.id, order.final_render?.format).then((message) => {
          if (message) {
            this.shareMessage.set(message);
          }
          this.sharing.set(false);
        });
      },
      error: () => {
        this.shareMessage.set('Could not prepare this portrait for sharing. Use Download, then share from your device.');
        this.sharing.set(false);
      }
    });
  }

  protected openSupport(topic: SupportTopic = 'other') {
    this.support.open({
      topic,
      orderId: this.order()?.id ?? this.orderId
    });
  }

  protected startPrintCheckout(option: PrintOptionOut) {
    const order = this.order();
    if (!order || this.busyPrintSku()) {
      return;
    }
    this.errorMessage.set('');
    this.busyPrintSku.set(option.sku);
    this.api.checkoutPrint(order.id, option.sku, {
      sessionId: this.stripeSessionId,
      accessToken: this.accessToken
    }, option.charged_price_label).subscribe({
      next: (checkout) => {
        this.busyPrintSku.set(null);
        this.finishCheckout(checkout);
      },
      error: (error) => {
        this.busyPrintSku.set(null);
        this.errorMessage.set(this.errorText(error, 'Could not start print checkout.'));
      }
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
      return 'The poster is on the way.';
    }
    if (printOrder.status === 'draft') {
      return this.printDeliveryCopy(
        printOrder,
        'Your print order is saved as a Printful draft for review. We will email you when it moves forward.'
      );
    }
    if (printOrder.status === 'submitted' || printOrder.status === 'in_production') {
      return 'The print order has been sent to production. We will email shipping details when Printful provides tracking.';
    }
    if (printOrder.status === 'on_hold') {
      return 'The print order is on hold and may need manual review.';
    }
    if (printOrder.status === 'failed') {
      return 'The print order could not be completed. Contact support and we will fix it.';
    }
    return this.printDeliveryCopy(printOrder, 'We are preparing the poster file for Printful.');
  }

  protected printProofCaption(printOrder: PrintOrderOut) {
    return printOrder.status === 'draft' ? 'Poster proof prepared' : 'Print proof prepared';
  }

  protected trackPrintOrder(_index: number, printOrder: PrintOrderOut) {
    return printOrder.id;
  }

  protected printProofDisplayUrl(printOrder: PrintOrderOut) {
    return printOrder.print_proof_url || null;
  }

  protected printProofLoaded(printOrder: PrintOrderOut) {
    return this.loadedPrintProofUrls()[printOrder.id] === printOrder.print_proof_url;
  }

  protected markPrintProofLoaded(printOrder: PrintOrderOut, proofUrl: string) {
    this.loadedPrintProofUrls.update((urls) => (
      urls[printOrder.id] === proofUrl ? urls : { ...urls, [printOrder.id]: proofUrl }
    ));
  }

  protected printDeliveryCopy(printOrder: PrintOrderOut, fallback: string) {
    const shipping = printOrder.shipping_delivery_label;
    if (!shipping) {
      return fallback;
    }
    const method = printOrder.shipping_method_name || 'Free shipping';
    return `${fallback} ${method}: ${shipping}.`;
  }

  private finishCheckout(checkout: CheckoutResponse) {
    const checkoutUrl = checkout.checkout_url;
    if (checkoutUrl) {
      if (checkoutUrl.startsWith('http')) {
        window.location.href = checkoutUrl;
        return;
      }
      if (checkoutUrl.startsWith('/')) {
        window.location.href = checkoutUrl;
        return;
      }
    }
    window.location.href = `/order-success/${checkout.order_id}`;
  }

  private errorText(error: unknown, fallback: string) {
    const detail = (error as { error?: { detail?: unknown } })?.error?.detail;
    return typeof detail === 'string' ? detail : fallback;
  }

  private hasActivePrintWorkflow(order: OrderOut | null) {
    const printOrder = order?.print_orders?.[0];
    if (!printOrder) {
      return false;
    }
    return printOrder.payment_status === 'pending'
      || ['checkout_pending', 'dispatching', 'queued', 'fulfilling', 'preparing_asset'].includes(printOrder.status);
  }
}
