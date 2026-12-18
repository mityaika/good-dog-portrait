import { NgFor, NgIf } from '@angular/common';
import { Component, effect } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { SupportTopic } from './models';
import { ApiService } from './services/api.service';
import { SupportService } from './services/support.service';

type SupportTopicContent = {
  key: SupportTopic;
  label: string;
  answer: string;
};

const SUPPORT_TOPICS: SupportTopicContent[] = [
  {
    key: 'order_help',
    label: 'Order help',
    answer: 'Each portrait is custom-made and is not refundable once production begins, except where required by law. If there is a clear issue with your portrait or print order, contact support and we will review it for a corrected remake or other required remedy.'
  },
  {
    key: 'upload_requirements',
    label: 'Upload requirements',
    answer: 'Use one clear dog photo with the face visible. Cats, people, multiple pets, screenshots, documents, and very blurry photos are not supported at launch.'
  },
  {
    key: 'hd_delivery',
    label: 'HD delivery',
    answer: 'After checkout, the clean HD portrait appears on the order page and in My Gallery. We also email the download link to the checkout address.'
  },
  {
    key: 'gallery_access',
    label: 'Gallery access',
    answer: 'Open My Gallery with the same email used at Stripe Checkout. We send a short sign-in code so you can access purchases from another browser or device.'
  },
  {
    key: 'checkout_payment',
    label: 'Checkout or payment',
    answer: 'Stripe handles checkout. If payment is pending, failed, duplicated, or the order did not unlock after payment, send the order link or checkout email.'
  },
  {
    key: 'print_shipping',
    label: 'Prints or shipping',
    answer: 'Print status appears on the order page and in My Gallery. We email updates as a print moves through review, production, and shipping.'
  },
  {
    key: 'privacy_deletion',
    label: 'Privacy or deletion',
    answer: 'Customer uploads and portraits are not used in public samples unless you opt in. Send a request for access, correction, export, or deletion.'
  },
  {
    key: 'other',
    label: 'Other',
    answer: 'Send a short message with the checkout email and any order link you have. Support will review clear portrait, print, delivery, or fulfillment issues for a corrected remake or other required remedy.'
  }
];

@Component({
  selector: 'app-support-widget',
  standalone: true,
  imports: [FormsModule, NgFor, NgIf],
  template: `
    <div class="modal-backdrop support-backdrop" *ngIf="support.isOpen()" (click)="close()">
      <section data-private
        class="modal support-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="support-title"
        (click)="$event.stopPropagation()"
      >
        <button type="button" class="close" aria-label="Close support" (click)="close()">x</button>
        <p class="eyebrow">Support</p>
        <h2 id="support-title">{{ requestSent ? 'Thank you' : 'How can we help?' }}</h2>

        <ng-container *ngIf="!requestSent; else sentState">
          <label>
            Topic
            <select name="support-topic" [(ngModel)]="selectedTopic" (ngModelChange)="topicChanged()">
              <option *ngFor="let topic of topics" [value]="topic.key">{{ topic.label }}</option>
            </select>
          </label>

          <div class="support-answer">
            <strong>{{ selectedTopicContent().label }}</strong>
            <p>{{ selectedTopicContent().answer }}</p>
          </div>

          <button type="button" class="secondary wide" *ngIf="!requestOpen" (click)="openRequestForm()">
            Send a request
          </button>

          <form class="support-form" *ngIf="requestOpen" (ngSubmit)="sendRequest()">
            <label>
              Email
              <input type="email" name="support-email" [(ngModel)]="email" autocomplete="email" required>
            </label>
            <label>
              Order ID or link
              <input type="text" name="support-order" [(ngModel)]="orderId" autocomplete="off">
            </label>
            <label>
              Message
              <textarea
                name="support-message"
                [(ngModel)]="message"
                minlength="10"
                maxlength="2000"
                required
              ></textarea>
            </label>
            <p class="error" *ngIf="errorMessage">{{ errorMessage }}</p>
            <div class="support-actions">
              <button type="button" class="secondary" (click)="requestOpen = false" [disabled]="sending">
                Back
              </button>
              <button type="submit" class="primary" [disabled]="sending">
                {{ sending ? 'Sending' : 'Send request' }}
              </button>
            </div>
          </form>
        </ng-container>

        <ng-template #sentState>
          <div class="support-answer">
            <strong>Request sent.</strong>
            <p>Thank you. We will reply by email.</p>
          </div>
          <button type="button" class="primary wide" (click)="close()">Close</button>
        </ng-template>
      </section>
    </div>
  `
})
export class SupportWidgetComponent {
  topics = SUPPORT_TOPICS;
  requestOpen = false;
  requestSent = false;
  sending = false;
  errorMessage = '';
  selectedTopic: SupportTopic = 'order_help';
  email = '';
  orderId = '';
  message = '';

  constructor(
    public readonly support: SupportService,
    private readonly api: ApiService
  ) {
    effect(() => {
      if (!this.support.isOpen()) {
        return;
      }
      const context = this.support.context();
      this.selectedTopic = context.topic ?? 'order_help';
      this.orderId = context.orderId ?? '';
      this.message = '';
      this.requestOpen = false;
      this.requestSent = false;
      this.sending = false;
      this.errorMessage = '';
    });
  }

  protected selectedTopicContent() {
    if (this.selectedTopic === 'upload_requirements' && this.api.photoCleanupEnabled()) {
      return {
        key: 'upload_requirements', label: 'Upload requirements',
        answer: 'Use a clear photo of exactly one dog. Incidental people are okay when the dog’s identifying features are visible. Other animals, screenshots, documents, and very blurry photos are not supported. Artwork is checked before it appears.'
      };
    }
    return this.topics.find((topic) => topic.key === this.selectedTopic) ?? this.topics[0];
  }

  protected topicChanged() {
    this.requestSent = false;
    this.errorMessage = '';
  }

  protected openRequestForm() {
    this.requestOpen = true;
    this.requestSent = false;
    this.errorMessage = '';
  }

  protected sendRequest() {
    const message = this.message.trim();
    if (message.length < 10) {
      this.errorMessage = 'Add a little more detail so support can help.';
      return;
    }
    this.sending = true;
    this.errorMessage = '';
    this.api.sendSupportRequest({
      email: this.email,
      topic: this.selectedTopic,
      message,
      order_id: this.orderId.trim() || null,
      page_url: this.support.context().pageUrl ?? null
    }).subscribe({
      next: () => {
        this.sending = false;
        this.requestSent = true;
        this.requestOpen = false;
        this.message = '';
      },
      error: (error) => {
        this.sending = false;
        this.errorMessage = this.errorText(error, 'Could not send the request. Try again in a few minutes.');
      }
    });
  }

  protected close() {
    this.support.close();
  }

  private errorText(error: unknown, fallback: string) {
    const detail = (error as { error?: { detail?: unknown } })?.error?.detail;
    return typeof detail === 'string' ? detail : fallback;
  }
}
