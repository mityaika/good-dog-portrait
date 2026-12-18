import { NgClass, NgFor, NgIf } from '@angular/common';
import { Component, ElementRef, OnDestroy, OnInit, ViewChild, effect, signal } from '@angular/core';
import { Router, RouterLink } from '@angular/router';
import { Subscription, TimeoutError, catchError, of, timeout } from 'rxjs';
import {
  CheckoutResponse,
  PetPresentation,
  PreviewImageOut,
  PreviewResponse,
  PrintOptionOut,
  StyleOut
} from '../models';
import { EmailVerificationComponent } from '../email-verification.component';
import { ApiService } from '../services/api.service';
import { PreviewFunnelService, FunnelReason } from '../services/preview-funnel.service';
import { previewPortraitShareText } from '../share-copy';

type Stage = 'idle' | 'uploading' | 'config_ready' | 'previewing' | 'ready' | 'checkout';
type PresentationOption = {
  key: PetPresentation;
  label: string;
  description: string;
};
type StylePreview = {
  image: string;
  alt: string;
};
type SharePanel = {
  previewImageId: string;
  shareUrl: string;
  imageUrl: string;
  copyStatus: string;
};
type CheckoutReturnState = {
  version: 1;
  createdAt: number;
  uploadId: string;
  fileName: string;
  preview: PreviewResponse | null;
  selectedPreviewId: string | null;
  selectedStyle: string;
  selectedPresentation: PetPresentation;
  lastRenderedStyle: string | null;
  lastRenderedPresentation: PetPresentation | null;
};

const CHECKOUT_RETURN_STATE_KEY = 'dps.checkoutReturnState';
const CHECKOUT_RETURN_STATE_MAX_AGE_MS = 30 * 60 * 1000;
const PREVIEW_POLL_TIMEOUT_MS = 15 * 60 * 1000;
const PENDING_PREVIEW_KEY = 'gdp.pendingPreview';
@Component({
  selector: 'app-studio-page',
  standalone: true,
  imports: [EmailVerificationComponent, NgClass, NgFor, NgIf, RouterLink],
  template: `
    <main class="studio-shell">
      <section class="studio-hero">
        <picture class="hero-picture" aria-hidden="true">
          <source media="(min-width: 1024px)" srcset="assets/hero/regal-court-hero-desktop.jpg">
          <source media="(min-width: 680px)" srcset="assets/hero/regal-court-hero-tablet.jpg">
          <img src="assets/hero/regal-court-hero-mobile.jpg" alt="" fetchpriority="high">
        </picture>
        <div class="studio-copy">
          <p class="eyebrow">Dog-only AI portrait studio</p>
          <h1>Turn your dog into wall art.</h1>
          <p class="lead">
            Upload one photo, preview portrait options, then download or print your favorite.
          </p>
        </div>
      </section>

      <section data-private class="empty-state" #verificationStep *ngIf="verificationRequired()">
        <h2>Verify your email for more previews</h2>
        <p>Your photo, style, and portraits stay here. Verified accounts can create ten sets per day.</p>
        <app-email-verification verifiedLabel="Continue creating" (verified)="studioVerified()" />
      </section>
      <section data-private class="studio-flow" aria-label="Portrait workflow" #readyStep>
        <section class="flow-section">
          <div class="step-heading">
            <span>1</span>
            <div>
              <h2>Upload one dog photo</h2>
              <p>JPG, PNG, WEBP, or HEIC. {{ uploadLimitLabel() }}
                {{ api.photoCleanupEnabled()
                  ? 'Show one dog clearly. People in the background are okay when your dog’s identifying features are visible.'
                  : 'Clear face, centered subject, no people.' }}</p>
            </div>
          </div>
          <input #photoInput type="file" aria-label="Choose dog photo"
            accept="image/jpeg,image/mpo,image/png,image/webp,image/heic,image/heif"
            [disabled]="configurationLocked()" (change)="onFile($event)">
          <button type="button" class="dropzone" [class.has-preview]="uploadPreviewUrl()"
            [attr.aria-label]="fileName() || uploadId() ? 'Change photo' : 'Choose dog photo'"
            aria-describedby="photo-status" [disabled]="configurationLocked()" (click)="openUpload()">
            <img *ngIf="uploadPreviewUrl() as previewUrl" class="upload-preview" [src]="previewUrl"
              alt="Selected dog photo preview" (error)="uploadPreviewUrl.set(null)">
            <span class="drop-icon" aria-hidden="true" *ngIf="!uploadPreviewUrl()">+</span>
            <span class="upload-copy">
              <strong>{{ fileName() || (uploadId() ? 'Change photo' : 'Choose dog photo') }}</strong>
              <small id="photo-status" role="status">{{ uploadConfirmation() || (stage() === 'uploading'
                ? 'Checking your photo...' : uploadId() ? 'Photo ready. Choose the look below.'
                : 'Free watermarked previews. HD downloads and prints are optional.') }}</small>
            </span>
          </button>
          <div class="studio-status" aria-live="polite" *ngIf="errorMessage()">
            <p class="error">{{ errorMessage() }}</p>
          </div>
        </section>

        <label *ngIf="api.facePrivacyAvailable()" class="privacy-choice">
          <input type="checkbox" [checked]="maskHumanFaces()" [disabled]="isBusy()" (change)="changeFacePrivacy($event)">
          Cover detected human faces before AI processing (optional). Choose this before uploading.
        </label>

        <section class="flow-section" [class.disabled-section]="!uploadId()">
          <div class="step-heading">
            <span>2</span>
            <div>
              <h2>Choose the look</h2>
              <p>Pick a gender cue and style. Nothing renders until you press the button.</p>
            </div>
          </div>
          <div class="field-group-label">Dog gender</div>
          <div class="segmented-control" role="radiogroup" aria-label="Dog gender">
            <button
              type="button"
              *ngFor="let option of presentationOptions"
              class="segment-option"
              [class.active]="selectedPresentation() === option.key"
              [disabled]="isBusy() || !uploadId()"
              (click)="choosePresentation(option.key)"
              role="radio"
              [attr.aria-checked]="selectedPresentation() === option.key"
            >
              <span>{{ option.label }}</span>
              <small>{{ option.description }}</small>
            </button>
          </div>

          <div class="field-group-label">Portrait style</div>
          <div class="style-carousel" *ngIf="activeStyle() as style">
            <button type="button" class="carousel-control" aria-label="Previous style" [disabled]="isBusy()" (click)="previousStyle()">
              &lsaquo;
            </button>
            <article class="style-carousel-card" [ngClass]="styleMockupClass(style.key)">
              <div class="style-mockup">
                <img loading="lazy" [src]="stylePreview(style.key).image" [alt]="stylePreview(style.key).alt">
              </div>
              <div class="style-card-copy">
                <span>Selected style</span>
                <h3>{{ style.name }}</h3>
                <p>{{ style.description }}</p>
              </div>
            </article>
            <button type="button" class="carousel-control" aria-label="Next style" [disabled]="isBusy()" (click)="nextStyle()">
              &rsaquo;
            </button>
          </div>

          <div class="style-dots" role="radiogroup" aria-label="Portrait style">
            <button
              type="button"
              *ngFor="let style of styles(); let index = index"
              [class.active]="selectedStyle() === style.key"
              [disabled]="isBusy()"
              (click)="chooseStyle(style.key)"
              role="radio"
              [attr.aria-checked]="selectedStyle() === style.key"
              [attr.aria-label]="'Choose ' + style.name + ' style'"
            >
              <span>{{ index + 1 }}</span>
            </button>
          </div>
        </section>

        <section class="flow-section render-section">
          <div class="step-heading">
            <span>3</span>
            <div>
              <h2>Make previews</h2>
              <p class="render-summary-line">
                <span>{{ selectedPresentationLabel() }}</span>
                <span aria-hidden="true">&bull;</span>
                <span>{{ selectedStyleLabel() }}</span>
                <span aria-hidden="true">&bull;</span>
                <span>{{ compactFileName() }}</span>
              </p>
            </div>
          </div>
          <button type="button" class="primary wide render-button" [disabled]="!canRender()" (click)="renderSelectedConfiguration()">
            <span class="button-spinner" *ngIf="stage() === 'previewing'" aria-hidden="true"></span>
            <span>{{ renderCtaLabel() }}</span>
          </button>
        </section>
      </section>

      <section data-private class="preview-section" *ngIf="previewCardsVisible()">
        <div class="section-heading preview-heading">
          <div>
            <h2>{{ previewSectionHeading() }}</h2>
            <p>{{ previewSectionSubtitle() }}</p>
          </div>
          <button type="button" class="secondary" [disabled]="!canRender()" (click)="renderSelectedConfiguration()">
            {{ previewDirty() ? 'Create updated previews' : 'Create again' }}
          </button>
        </div>
        <p class="status stale-status" *ngIf="previewDirty()">
          Your choices changed. Create updated previews before choosing one.
        </p>
        <p class="status partial-status" role="status" *ngIf="partialPreviewWarning() as warning">
          {{ warning }}
        </p>
        <div class="preview-value-strip">
          <strong>Free preview</strong>
          <span>Digital portraits from {{ hdPriceLabel() }} · Prints from {{ printStartingPriceLabel() }}</span>
        </div>
        <div class="purchase-panel" *ngIf="activePanelPreview() as activePreview">
          <div class="purchase-preview-column">
            <div class="selected-preview-frame" #previewFrame>
              <ng-container *ngIf="previewImageUrl(activePreview) as imageUrl; else selectedPreviewUnavailable">
                <img
                  [src]="imageUrl"
                  alt="Selected watermarked dog portrait preview"
                  (load)="previewImageLoaded($event, activePreview)"
                  (error)="handlePreviewImageError(imageUrl)"
                >
                <button
                  type="button"
                  class="primary preview-share-overlay"
                  (click)="shareSelectedPreview()"
                  [disabled]="!previewImageActionable(activePreview) || sharingImageId() === activePreview.id"
                  [attr.aria-label]="sharingImageId() === activePreview.id ? 'Sharing preview' : 'Share active preview'"
                  [attr.aria-busy]="sharingImageId() === activePreview.id"
                  title="Share active preview"
                >
                  <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
                    <circle cx="18" cy="5" r="3"></circle>
                    <circle cx="6" cy="12" r="3"></circle>
                    <circle cx="18" cy="19" r="3"></circle>
                    <path d="m8.6 10.5 6.8-4M8.6 13.5l6.8 4"></path>
                  </svg>
                </button>
              </ng-container>
              <ng-template #selectedPreviewUnavailable>
                <div class="preview-placeholder-visual gallery-status-visual">
                  <span>{{ previewImagePlaceholderLabel(activePreview, true) }}</span>
                  <button type="button" class="secondary" (click)="reloadPreviewResult()">Reload preview</button>
                </div>
              </ng-template>
            </div>
            <div class="preview-picker-row" aria-label="Generated preview choices">
              <article
                class="preview-card preview-thumb-card"
                *ngFor="let image of previewImages(); trackBy: trackPreviewImage"
                [ngClass]="{ selected: selectedPreview()?.id === image.id, stale: previewDirty(), partial: !previewImageReady(image) }"
              >
                <button
                  type="button"
                  class="image-button"
                  [attr.aria-label]="'Select portrait ' + (image.slot_index + 1)"
                  [attr.aria-pressed]="selectedPreview()?.id === image.id"
                  (click)="select(image)"
                  [disabled]="!previewImageActionable(image)"
                >
                  <ng-container *ngIf="previewImageUrl(image) as imageUrl; else thumbPreviewUnavailable">
                    <img
                      [src]="imageUrl"
                      alt="Watermarked dog portrait preview"
                      (error)="handlePreviewImageError(imageUrl)"
                    >
                  </ng-container>
                  <ng-template #thumbPreviewUnavailable>
                    <div class="preview-placeholder-visual gallery-status-visual">
                      <span>{{ previewImagePlaceholderLabel(image, false) }}</span>
                    </div>
                  </ng-template>
                </button>
              </article>
              <article
                class="preview-card placeholder preview-thumb-card"
                *ngFor="let slotIndex of placeholderSlots(); trackBy: trackPreviewSlot"
                aria-label="Painting another preview"
              >
                <div class="preview-placeholder-visual" aria-hidden="true"></div>
              </article>
            </div>
            <div class="inline-preview-progress" *ngIf="stage() === 'previewing'">
              <span class="mini-spinner" aria-hidden="true"></span>
              <div>
                <h2 aria-live="polite">{{ generationHeading() }}</h2>
                <p>{{ generationStatusMessage() }}</p>
                <button *ngIf="previewConnectionNotice()" type="button" class="secondary" (click)="recoverPreview()">Check preview status</button>
                <p class="preview-progress-label">{{ previewProgressLabel() }}</p>
              </div>
            </div>
            <button
              type="button"
              class="primary share-free-button"
              (click)="shareSelectedPreview()"
              [disabled]="!previewImageActionable(activePreview) || sharingImageId() === activePreview.id"
            >
              <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
                <circle cx="18" cy="5" r="3"></circle>
                <circle cx="6" cy="12" r="3"></circle>
                <circle cx="18" cy="19" r="3"></circle>
                <path d="m8.6 10.5 6.8-4M8.6 13.5l6.8 4"></path>
              </svg>
              <span>{{ sharingImageId() === activePreview.id ? 'Sharing preview' : 'Share free preview' }}</span>
            </button>
            <div class="share-panel" *ngIf="sharePanel()?.previewImageId === activePreview.id && sharePanel()?.copyStatus">
              <p class="status">{{ sharePanel()?.copyStatus }}</p>
            </div>
          </div>

          <div class="purchase-choice-column">
            <div class="purchase-panel-header">
              <p class="eyebrow">Choose your package</p>
              <h3>Choose your portrait package</h3>
            </div>
            <article class="purchase-choice-card featured print-package-card" *ngIf="printPackageOptions().length">
              <div>
                <h3>Paper Print Package</h3>
                <p>Printed poster with the clean HD download included.</p>
              </div>
              <div class="purchase-price">from {{ printStartingPriceLabel() }}</div>
              <ul class="purchase-benefits">
                <li>Matte paper poster</li>
                <li>Clean HD download included</li>
                <li>HD link emailed when ready</li>
                <li>Free shipping</li>
              </ul>
              <div class="print-package-sizes" aria-label="Print size">
                <button
                  type="button"
                  *ngFor="let option of printPackageOptions()"
                  [class.active]="selectedPrintPackage()?.sku === option.sku"
                  [attr.aria-pressed]="selectedPrintPackage()?.sku === option.sku"
                  [disabled]="stage() === 'checkout'"
                  (click)="selectPrintPackage(option.sku)"
                >
                  <span class="print-package-option-label">
                    <span>{{ option.size_label }}</span>
                    <small class="print-package-badge popular" *ngIf="option.sku === 'poster_12x18'">Most Popular</small>
                    <small class="print-package-badge value" *ngIf="option.sku === 'poster_16x24'">Best Value</small>
                  </span>
                  <strong>{{ option.charged_price_label }}</strong>
                </button>
              </div>
              <p class="purchase-note">Stripe collects your shipping address. We show the delivery estimate after checkout.</p>
              <button
                type="button"
                class="primary wide"
                (click)="orderSelectedPrintPackage()"
                [disabled]="!previewImageActionable(activePreview)"
              >
                Order {{ selectedPrintPackage()?.size_label || 'print' }} package — {{ selectedPrintPackage()?.charged_price_label }}
              </button>
            </article>
            <article class="purchase-choice-card">
              <div>
                <h3>HD Digital</h3>
                <p>Clean high-resolution portrait for sharing, saving, or printing yourself.</p>
              </div>
              <div class="purchase-price">{{ hdPriceLabel() }}</div>
              <ul class="purchase-benefits">
                <li>No watermark</li>
                <li>Clean HD portrait</li>
                <li>Email link when ready</li>
              </ul>
              <button
                type="button"
                class="primary wide"
                (click)="unlockSelectedPreview()"
                [disabled]="!previewImageActionable(activePreview)"
              >
                Get HD Digital — {{ hdPriceLabel() }}
              </button>
            </article>
            <p class="purchase-note">
              Review the
              <a class="purchase-policy-link" routerLink="/remake-policy" target="_blank" rel="noopener noreferrer">Custom Portrait & Remake Policy</a>
              before checkout.
            </p>
          </div>
        </div>
      </section>

      <section data-private class="generation-state" #generationState *ngIf="(stage() === 'previewing' && previewImages().length === 0) || renderErrorMessage()">
        <ng-container *ngIf="stage() === 'previewing'">
          <div class="spinner" aria-hidden="true"></div>
          <h2 aria-live="polite">{{ generationHeading() }}</h2>
          <p role="status">{{ generationStatusMessage() }}</p>
          <button *ngIf="previewConnectionNotice()" type="button" class="secondary" [disabled]="recoveringRequest()" (click)="recoverPreview()">Check preview status</button>
          <button *ngIf="requestNotFound()" type="button" class="secondary" [disabled]="recoveringRequest()" (click)="resendPreviewRequest()">Retry connection</button>
          <p class="preview-progress-label">{{ previewProgressLabel() }}</p>
        </ng-container>
        <ng-container *ngIf="stage() !== 'previewing' && renderErrorMessage()">
          <h2>Your preview needs another try.</h2>
          <p>{{ renderErrorMessage() }}</p>
          <button type="button" class="primary" [disabled]="!canRender()" (click)="renderSelectedConfiguration()">Try again</button>
        </ng-container>
      </section>

      <div class="busy-overlay" *ngIf="stage() === 'checkout'">
        <div class="spinner" aria-hidden="true"></div>
        <strong>{{ stageLabel() }}</strong>
        <span>{{ message() }}</span>
      </div>

    </main>
  `
})
export class StudioPageComponent implements OnDestroy, OnInit {
  @ViewChild('photoInput') private photoInput?: ElementRef<HTMLInputElement>;
  @ViewChild('readyStep') private readyStep?: ElementRef<HTMLElement>;
  @ViewChild('verificationStep') private verificationStep?: ElementRef<HTMLElement>;
  @ViewChild('generationState') private generationState?: ElementRef<HTMLElement>;
  @ViewChild('previewFrame') private previewFrame?: ElementRef<HTMLElement>;

  readonly presentationOptions: PresentationOption[] = [
    {
      key: 'neutral',
      label: 'Neutral',
      description: 'No gendered clothing cues.'
    },
    {
      key: 'female',
      label: 'Female',
      description: 'Feminine accessories; avoids masculine suits.'
    },
    {
      key: 'male',
      label: 'Male',
      description: 'Tailored formal details when the style calls for it.'
    }
  ];
  readonly stylePreviews: Record<string, StylePreview> = {
    rococo_gold: {
      image: 'assets/style-previews/rococo-gold.png',
      alt: 'Rococo Gold sample dog portrait preview'
    },
    florentine_ivory: {
      image: 'assets/style-previews/florentine-ivory.png',
      alt: 'Florentine Ivory Labrador Retriever sample dog portrait preview'
    },
    rococo_azure: {
      image: 'assets/style-previews/rococo-azure.png',
      alt: 'Rococo Azure Poodle sample dog portrait preview'
    },
    rococo_pink: {
      image: 'assets/style-previews/rococo-pink.png',
      alt: 'Rococo Pink Cavalier King Charles Spaniel sample dog portrait preview'
    },
    naval_commander: {
      image: 'assets/style-previews/naval-commander.png?v=mantle',
      alt: 'German Shepherd in a gold-trimmed navy mantle, resting with both front paws on a cushion'
    },
    renaissance_noble: {
      image: 'assets/style-previews/renaissance-noble-golden-retriever.png',
      alt: 'Renaissance Noble Golden Retriever sample dog portrait preview'
    },
    regal_commander: {
      image: 'assets/style-previews/regal-court.jpg',
      alt: 'Regal Court sample dog portrait preview'
    },
    baroque_red: {
      image: 'assets/style-previews/baroque-red.jpg',
      alt: 'Baroque Red sample dog portrait preview'
    }
  };
  readonly previewProgressMessages = ['Creating your preview...'];
  readonly checkoutProgressMessages = [
    'Opening secure Stripe checkout...',
    'Preparing your selected preview...',
    'Connecting to secure payment...'
  ];

  recoveringRequest = signal(false);
  requestNotFound = signal(false);
  private uploadSequence = 0;
  private photoAttemptId = '';
  private pendingRequest: { requestId: string; uploadId: string; style: string; presentation: PetPresentation; startedAt: number; acceptedAt?: number } | null = null;
  private acceptedPreviewAt = 0;
  private displayObserver?: IntersectionObserver;
  styles = signal<StyleOut[]>([]);
  uploadId = signal<string | null>(null);
  maskHumanFaces = signal(false);
  uploadPreviewUrl = signal<string | null>(null);
  uploadConfirmation = signal('');
  fileName = signal('');
  preview = signal<PreviewResponse | null>(null);
  previewDirty = signal(false);
  selectedPreview = signal<PreviewImageOut | null>(null);
  sharingImageId = signal<string | null>(null);
  sharePanel = signal<SharePanel | null>(null);
  unavailablePreviewImageUrls = signal<Record<string, true>>({});
  stage = signal<Stage>('idle');
  message = signal('');
  errorMessage = signal('');
  verificationRequired = signal(false);
  renderErrorMessage = signal('');
  providerRetryNotice = signal('');
  previewConnectionNotice = signal('');
  providerRetryCountdown = signal<number | null>(null);
  selectedStyle = signal('renaissance_noble');
  selectedStyleIndex = signal(0);
  selectedPresentation = signal<PetPresentation>('neutral');
  selectedPrintSku = signal('poster_12x18');
  lastRenderedStyle = signal<string | null>(null);
  lastRenderedPresentation = signal<PetPresentation | null>(null);
  private uploadPreviewObjectUrl: string | null = null;
  private previewPollTimer: ReturnType<typeof setTimeout> | null = null;
  private previewPollRequest: Subscription | null = null;
  private previewPollFailures = 0;
  private previewRevealTimer: ReturnType<typeof setTimeout> | null = null;
  private previewPollStartedAt = 0;
  private progressTimer: ReturnType<typeof setInterval> | null = null;
  private providerRetryTimer: ReturnType<typeof setInterval> | null = null;
  private previewUrlRefreshTimer: ReturnType<typeof setTimeout> | null = null;
  private previewUrlRefreshInFlight = false;
  private refreshedPreviewImageUrls = new Set<string>();
  private shareFiles = new Map<string, File>();
  private previewWakeLock: WakeLockSentinel | null = null;
  private previewWakeLockPending = false;
  private destroyed = false;
  private readonly handleVisibilityChange = () => {
    void this.syncPreviewWakeLock();
    if (document.visibilityState === 'visible') {
      this.resumePreviewPoll();
      this.observeCurrentPreview();
    }
  };
  private readonly handleOnline = () => this.resumePreviewPoll();
  private readonly handlePageShow = (event: PageTransitionEvent) => {
    if (this.isHistoryNavigation(event)) {
      this.restoreCheckoutReturnState();
    }
  };

  constructor(
    readonly api: ApiService,
    private readonly router: Router,
    private readonly funnel: PreviewFunnelService
  ) {
    effect(() => {
      void this.syncPreviewWakeLock();
    });
  }

  ngOnInit() {
    this.funnel.track('landing_viewed', {}, 'studio');
    this.restorePendingRequest();
    window.addEventListener('online', this.handleOnline);
    window.addEventListener('pageshow', this.handlePageShow);
    document.addEventListener('visibilitychange', this.handleVisibilityChange);
    if (this.isHistoryNavigation()) {
      this.restoreCheckoutReturnState();
    }
    const restoredRequest = this.pendingRequest;
    this.api.styles().subscribe((styles) => {
      this.styles.set(styles);
      // A late carousel can push the restored status below the viewport.
      if (restoredRequest && this.pendingRequest === restoredRequest && !this.readyPreviewImages().length) {
        this.scrollToGenerationState();
      }
      const selectedStyle = this.selectedStyle();
      const selectedIndex = styles.findIndex((style) => style.key === selectedStyle);
      if (selectedIndex >= 0) {
        this.selectedStyleIndex.set(selectedIndex);
        return;
      }
      this.selectedStyle.set(styles[0]?.key ?? 'renaissance_noble');
      this.selectedStyleIndex.set(0);
    });
  }

  changeFacePrivacy(event: Event) {
    if (this.isBusy()) return;
    this.uploadSequence++;
    this.maskHumanFaces.set((event.target as HTMLInputElement).checked);
    this.resetPreviewState();
    this.clearUploadPreview();
    this.fileName.set('');
    this.stage.set('idle');
    this.message.set('');
    this.uploadConfirmation.set('Choose your dog photo to apply this privacy setting.');
  }

  openUpload() {
    if (this.configurationLocked()) return;
    this.funnel.track('upload_opened', { entry_point: 'uploader' });
    this.photoInput?.nativeElement.click();
  }

  uploadLimitLabel() {
    const limit = this.api.maxUploadBytes();
    return limit ? `Up to ${Math.round(limit / 1024 / 1024)} MB.` : '';
  }

  configurationLocked() { return this.stage() === 'previewing' || this.stage() === 'checkout'; }

  onFile(event: Event) {
    const input = event.target as HTMLInputElement;
    const file = input.files?.[0];
    if (!file || this.configurationLocked()) return;
    const sequence = ++this.uploadSequence;
    this.photoAttemptId = crypto.randomUUID();
    this.funnel.track('photo_selected', { attempt_id: this.photoAttemptId });
    this.resetPreviewState();
    this.fileName.set(file.name);
    this.setUploadPreview(file);
    input.value = '';
    this.stage.set('uploading');
    this.message.set('Checking your photo...');
    this.api.uploadDogPhoto(file, this.maskHumanFaces()).pipe(
      timeout(60_000),
      catchError(error => {
        if (sequence !== this.uploadSequence || this.destroyed) return of(null);
        this.funnel.track('photo_rejected', { attempt_id: this.photoAttemptId, stage: 'upload', reason: this.uploadErrorReason(error) });
        this.fail(this.uploadErrorText(error));
        return of(null);
      })
    ).subscribe(upload => {
      if (!upload || sequence !== this.uploadSequence || this.destroyed) return;
      if (!upload.validation.allowed) {
        this.funnel.track('photo_rejected', { attempt_id: this.photoAttemptId, stage: 'upload', reason: 'subject' });
        this.fail('Choose a clear photo of one dog with the face visible.');
        return;
      }
      this.uploadId.set(upload.upload_id);
      if (upload.prepared_thumbnail_url) {
        this.clearUploadPreview();
        this.uploadPreviewUrl.set(upload.prepared_thumbnail_url);
      }
      this.uploadConfirmation.set(upload.faces_masked ? 'Detected human faces covered. Original dog detail preserved.' : '');
      this.funnel.track('photo_accepted', { attempt_id: this.photoAttemptId });
      this.stage.set('config_ready');
      this.message.set('');
      setTimeout(() => {
        if (sequence === this.uploadSequence && !this.destroyed) {
          this.readyStep?.nativeElement.scrollIntoView({ block: 'start', behavior: 'instant' });
        }
      });
    });
  }

  ngOnDestroy() {
    this.destroyed = true;
    this.uploadSequence++;
    this.displayObserver?.disconnect();
    window.removeEventListener('online', this.handleOnline);
    document.removeEventListener('visibilitychange', this.handleVisibilityChange);
    this.releasePreviewWakeLock();
    window.removeEventListener('pageshow', this.handlePageShow);
    this.clearPreviewReveal();
    this.clearPreviewPoll();
    this.clearPreviewUrlRefresh();
    this.clearProviderRetryCountdown();
    this.stopProgressMessages();
    this.clearUploadPreview();
  }

  chooseStyle(styleKey: string) {
    if (this.selectedStyle() === styleKey || this.isBusy()) {
      return;
    }
    const index = this.styles().findIndex((style) => style.key === styleKey);
    this.selectedStyle.set(styleKey);
    this.selectedStyleIndex.set(Math.max(index, 0));
    this.markConfigurationChanged();
  }

  previousStyle() {
    const styles = this.styles();
    if (!styles.length || this.isBusy()) {
      return;
    }
    const nextIndex = (this.selectedStyleIndex() - 1 + styles.length) % styles.length;
    this.chooseStyle(styles[nextIndex].key);
  }

  nextStyle() {
    const styles = this.styles();
    if (!styles.length || this.isBusy()) {
      return;
    }
    const nextIndex = (this.selectedStyleIndex() + 1) % styles.length;
    this.chooseStyle(styles[nextIndex].key);
  }

  choosePresentation(presentation: PetPresentation) {
    if (this.selectedPresentation() === presentation || this.isBusy()) {
      return;
    }
    this.selectedPresentation.set(presentation);
    this.markConfigurationChanged();
  }

  renderSelectedConfiguration() {
    if (!this.canRender()) {
      return;
    }
    if (this.renderErrorMessage() || this.preview()?.status === 'failed') this.funnel.track('preview_retry_clicked', { stage: 'generation' });
    this.generatePreviews();
  }

  select(image: PreviewImageOut) {
    if (!this.previewImageActionable(image)) {
      return;
    }
    this.selectedPreview.set(image);
    this.api.selectPreview(image.id).subscribe();
  }

  unlockHd(image: PreviewImageOut) {
    if (!this.previewImageActionable(image)) {
      return;
    }
    this.select(image);
    this.errorMessage.set('');
    this.clearPreviewPoll();
    this.startCheckout(image);
  }

  sharePreview(image: PreviewImageOut) {
    if (!this.previewImageActionable(image)) {
      return;
    }
    this.errorMessage.set('');
    this.sharingImageId.set(image.id);
    this.api.sharePreview(image.id).pipe(
      catchError((error) => {
        this.errorMessage.set(this.errorText(error, 'Could not create a share link. Try again.'));
        this.sharingImageId.set(null);
        return of(null);
      })
    ).subscribe((share) => {
      this.sharingImageId.set(null);
      if (!share) {
        return;
      }
      this.sharePanel.set({
        previewImageId: image.id,
        shareUrl: share.share_url,
        imageUrl: share.image_url,
        copyStatus: ''
      });
      this.prefetchShareImage(share.image_url);
      this.openNativeImageShare(share.share_url, share.image_url, true);
    });
  }

  shareSelectedPreview() {
    const image = this.activePanelPreview();
    if (!image) {
      return;
    }
    this.sharePreview(image);
  }

  unlockSelectedPreview() {
    const image = this.activePanelPreview();
    if (!image) {
      return;
    }
    this.unlockHd(image);
  }

  selectPrintPackage(sku: string) {
    if (this.stage() === 'checkout') {
      return;
    }
    this.selectedPrintSku.set(sku);
  }

  printPackageOptions(): PrintOptionOut[] {
    return this.api.printPackageOptions();
  }

  selectedPrintPackage(): PrintOptionOut | null {
    const options = this.printPackageOptions();
    return options.find((option) => option.sku === this.selectedPrintSku())
      ?? options[0]
      ?? null;
  }

  orderSelectedPrintPackage() {
    const image = this.activePanelPreview();
    const selectedPackage = this.selectedPrintPackage();
    if (!image || !selectedPackage || !this.previewImageActionable(image)) {
      return;
    }
    this.select(image);
    this.startPrintPackageCheckout(image, selectedPackage.sku);
  }

  activeStyle() {
    return this.styles().find((style) => style.key === this.selectedStyle()) ?? this.styles()[0] ?? null;
  }

  selectedStyleLabel() {
    return this.styles().find((style) => style.key === this.selectedStyle())?.name ?? 'Selected style';
  }

  selectedPresentationLabel() {
    return this.presentationOptions.find((option) => option.key === this.selectedPresentation())?.label ?? 'Neutral';
  }

  renderedStyleLabel() {
    const key = this.lastRenderedStyle() ?? this.selectedStyle();
    return this.styles().find((style) => style.key === key)?.name ?? 'Rendered style';
  }

  renderedPresentationLabel() {
    const key = this.lastRenderedPresentation() ?? this.selectedPresentation();
    return this.presentationOptions.find((option) => option.key === key)?.label ?? 'Neutral';
  }

  previewReady() {
    return this.preview()?.status === 'ready';
  }

  previewImageActionable(image: PreviewImageOut) {
    const preview = this.preview();
    return !!preview
      && !this.previewDirty()
      && this.stage() !== 'checkout'
      && ['rendering', 'ready', 'failed'].includes(preview.status)
      && this.previewImageReady(image)
      && !this.unavailablePreviewImageUrls()[image.image_url]
      && preview.images.some((item) => item.id === image.id);
  }

  previewImageReady(image: PreviewImageOut) {
    return (image.render_status ?? 'ready') === 'ready';
  }

  previewImages() {
    return this.preview()?.images ?? [];
  }

  readyPreviewImages() {
    return this.previewImages().filter((image) => this.previewImageReady(image));
  }

  partialPreviewImages() {
    return this.previewImages().filter((image) => !this.previewImageReady(image));
  }

  previewImageUrl(image: PreviewImageOut) {
    return this.unavailablePreviewImageUrls()[image.image_url] ? null : image.image_url;
  }

  previewImagePlaceholderLabel(image: PreviewImageOut, selected: boolean) {
    if (this.refreshedPreviewImageUrls.has(image.image_url)) {
      return selected ? 'Your preview could not load. Reload it to try again.' : 'Unavailable';
    }
    return selected ? 'Refreshing preview' : 'Refreshing';
  }

  handlePreviewImageError(url: string) {
    this.funnel.track('preview_failed', { job_id: this.preview()?.preview_set_id, stage: 'delivery', reason: 'delivery' }, `${this.preview()?.preview_set_id}:delivery`);
    this.unavailablePreviewImageUrls.update((urls) => ({ ...urls, [url]: true }));
    if (!this.api.refreshAssetOnce(url)) {
      this.funnel.track('preview_failed', { job_id: this.preview()?.preview_set_id, stage: 'delivery', reason: 'delivery' }, `${this.preview()?.preview_set_id}:delivery`);
      return;
    }
    this.refreshedPreviewImageUrls.add(url);
    this.schedulePreviewUrlRefresh();
  }

  previewImageLoaded(event: Event, image: PreviewImageOut) {
    this.observePreviewDisplay(event.target as HTMLImageElement, image);
  }

  private observeCurrentPreview() {
    const element = this.previewFrame?.nativeElement.querySelector('img');
    const active = this.activePanelPreview();
    if (element?.complete && active) this.observePreviewDisplay(element, active);
  }

  private observePreviewDisplay(element: HTMLImageElement, image: PreviewImageOut) {
    this.displayObserver?.disconnect();
    const job = this.preview()?.preview_set_id;
    if (!job || !this.previewImageReady(image) || !element.naturalWidth) return;
    const record = () => {
      if (document.visibilityState !== 'visible' || this.preview()?.preview_set_id !== job || this.previewDirty()) return;
      this.funnel.track('preview_displayed', { job_id: job, style: image.style_key,
        elapsed_ms: Math.max(0, Date.now() - this.acceptedPreviewAt) }, job);
      this.displayObserver?.disconnect();
    };
    this.displayObserver = new IntersectionObserver(entries => {
      if (entries.some(entry => entry.isIntersecting && entry.intersectionRatio >= 0.5)) record();
    }, { threshold: 0.5 });
    this.displayObserver.observe(element);
  }

  reloadPreviewResult() {
    const id = this.preview()?.preview_set_id;
    if (!id) return;
    this.funnel.track('preview_retry_clicked', { job_id: id, stage: 'delivery' });
    this.unavailablePreviewImageUrls.set({});
    this.refreshPreviewUrls(id);
  }

  activePanelPreview() {
    const selected = this.selectedPreview();
    const images = this.previewImages();
    if (selected) {
      const refreshed = images.find((image) => image.id === selected.id);
      if (refreshed) {
        return refreshed;
      }
    }
    return images.find((image) => image.selected && this.previewImageReady(image))
      ?? this.readyPreviewImages()[0]
      ?? images[0]
      ?? null;
  }

  trackPreviewImage(_index: number, image: PreviewImageOut) {
    return image.id;
  }

  trackPreviewSlot(_index: number, slotIndex: number) {
    return slotIndex;
  }

  previewCardsVisible() {
    return this.previewImages().length > 0;
  }

  expectedPreviewCount() {
    const preview = this.preview();
    if (!preview) {
      return 0;
    }
    return preview.expected_image_count ?? Math.max(preview.images.length, 3);
  }

  placeholderSlots() {
    if (this.preview()?.status !== 'rendering') {
      return [];
    }
    const finishedSlots = new Set([
      ...this.previewImages().map(image => image.slot_index),
      ...(this.preview()?.failed_slot_indexes ?? []),
    ]);
    return Array.from({ length: this.expectedPreviewCount() }, (_, index) => index)
      .filter(index => !finishedSlots.has(index));
  }

  previewSectionHeading() {
    if (this.previewReady()) {
      return 'Pick one preview';
    }
    if (this.preview()?.status === 'failed') {
      return this.readyPreviewImages().length > 0 ? 'Some previews are ready' : 'Partial previews';
    }
    return 'Previews arriving';
  }

  previewSectionSubtitle() {
    if (this.previewReady()) {
      return `${this.renderedStyleLabel()} - ${this.renderedPresentationLabel()} gender - watermarked options`;
    }
    if (this.preview()?.status === 'failed') {
      return this.readyPreviewImages().length > 0
        ? 'Use any finished preview or render again.'
        : 'Rendering stopped before the full set was finished. Render again for a complete set.';
    }
    const readyCount = this.readyPreviewImages().length;
    const partialCount = this.partialPreviewImages().length;
    if (partialCount && !readyCount) {
      return 'Preview image is taking shape';
    }
    if (partialCount) {
      return `${readyCount} of ${this.expectedPreviewCount()} previews ready; ${partialCount} updating`;
    }
    return `${readyCount} of ${this.expectedPreviewCount()} previews ready`;
  }

  partialPreviewWarning() {
    if (!this.readyPreviewImages().length || this.previewDirty()) {
      return '';
    }
    const preview = this.preview();
    const failedCount = preview?.failed_slot_indexes?.length ?? 0;
    if (preview?.status === 'rendering' && failedCount > 0) {
      return 'Some previews could not be finished. We are still working on the remaining previews.';
    }
    if (preview?.status === 'failed') {
      return failedCount > 0
        ? `${this.readyPreviewImages().length} of ${this.expectedPreviewCount()} previews are ready. You can use the ones shown or render again.`
        : 'Some previews did not finish. You can use the ones shown or try again.';
    }
    return '';
  }

  generationHeading() {
    if (this.preview()?.failed_slot_indexes?.length) {
      return 'Finishing the remaining previews...';
    }
    if (this.readyPreviewImages().length > 0) {
      return 'First preview is ready. Painting the rest...';
    }
    if (this.partialPreviewImages().length > 0) {
      return 'First preview is taking shape...';
    }
    return this.preview() ? 'Creating your preview...' : 'Sending your preview request...';
  }

  generationStatusMessage() {
    if (this.previewConnectionNotice()) return this.previewConnectionNotice();
    const notice = this.providerRetryNotice();
    if (!notice) {
      return this.message();
    }
    const seconds = this.providerRetryCountdown();
    if (seconds === null) {
      return notice;
    }
    const unit = seconds === 1 ? 'second' : 'seconds';
    return `${notice} Retrying in ${seconds} ${unit}.`;
  }

  previewProgressLabel() {
    const ready = this.readyPreviewImages().length;
    return ready ? `${ready} of ${this.expectedPreviewCount()} previews ready.` : 'Your preview will appear here when it is ready.';
  }

  styleMockupClass(styleKey: string) {
    return 'mockup-' + styleKey;
  }

  stylePreview(styleKey: string) {
    return this.stylePreviews[styleKey] ?? this.stylePreviews['renaissance_noble'];
  }

  renderCtaLabel() {
    if (this.stage() === 'previewing') {
      return this.preview() ? 'Creating your preview...' : 'Sending request...';
    }
    return this.previewDirty() ? 'Create updated previews' : 'Create my free preview';
  }

  stageLabel() {
    const labels: Record<Stage, string> = {
      idle: 'Upload a photo',
      uploading: 'Validating upload',
      config_ready: 'Ready to render',
      previewing: 'Painting previews',
      ready: 'Choose a preview',
      checkout: 'Secure checkout'
    };
    return labels[this.stage()];
  }

  hdPriceLabel() {
    return this.api.hdPriceLabel();
  }

  printStartingPriceLabel() {
    return this.printPackageOptions()[0]?.charged_price_label ?? '';
  }

  canRender() {
    return !!this.uploadId() && !this.isBusy() && !this.verificationRequired();
  }

  isBusy() {
    return this.stage() === 'uploading' || this.stage() === 'previewing' || this.stage() === 'checkout';
  }

  compactFileName() {
    const name = this.fileName();
    if (!name) {
      return this.uploadId() ? 'Photo ready' : 'No photo yet';
    }
    if (name.length <= 26) {
      return name;
    }
    const dotIndex = name.lastIndexOf('.');
    const extension = dotIndex > -1 ? name.slice(dotIndex) : '';
    const base = dotIndex > -1 ? name.slice(0, dotIndex) : name;
    return `${base.slice(0, 17)}...${extension}`;
  }

  private markConfigurationChanged() {
    if (!this.uploadId()) {
      return;
    }
    this.errorMessage.set('');
    this.renderErrorMessage.set('');
    this.clearProviderRetryCountdown();
    this.sharePanel.set(null);
    this.sharingImageId.set(null);
    this.stage.set('config_ready');
    if (this.preview()) {
      this.previewDirty.set(true);
      this.selectedPreview.set(null);
      this.message.set('Settings changed. Render updated previews before choosing one.');
    } else {
      this.message.set('');
    }
  }

  studioVerified() {
    this.verificationRequired.set(false);
    this.generatePreviews();
  }

  private generatePreviews() {
    const uploadId = this.uploadId();
    if (!uploadId) {
      return;
    }
    this.pendingRequest = { requestId: crypto.randomUUID(), uploadId, style: this.selectedStyle(), presentation: this.selectedPresentation(), startedAt: Date.now() };
    this.persistPendingRequest();
    this.clearCheckoutReturnState();
    this.clearPreviewReveal();
    this.clearPreviewPoll();
    this.previewPollFailures = 0;
    this.previewConnectionNotice.set('');
    this.clearProviderRetryCountdown();
    const previousPreview = this.preview();
    const previousSelected = this.selectedPreview();
    const previousDirty = this.previewDirty();
    this.stage.set('previewing');
    this.startProgressMessages(this.previewProgressMessages);
    this.errorMessage.set('');
    this.renderErrorMessage.set('');
    this.previewDirty.set(false);
    this.preview.set(null);
    this.selectedPreview.set(null);
    this.unavailablePreviewImageUrls.set({});
    this.refreshedPreviewImageUrls.clear();
    this.sharePanel.set(null);
    this.sharingImageId.set(null);
    this.shareFiles.clear();
    this.previewPollStartedAt = Date.now();
    this.scrollToGenerationState();
    this.sendPreviewRequest(previousPreview, previousSelected, previousDirty);
  }

  private sendPreviewRequest(previousPreview: PreviewResponse | null = null, previousSelected: PreviewImageOut | null = null, previousDirty = false) {
    const pending = this.pendingRequest;
    if (!pending) return;
    this.recoveringRequest.set(true);
    this.requestNotFound.set(false);
    this.api.createPreviews(pending.uploadId, pending.style, pending.presentation, pending.requestId).pipe(
      timeout(20_000),
      catchError(error => {
        this.recoveringRequest.set(false);
        const detail = error?.error?.detail;
        if (error instanceof TimeoutError || error.status === 0 || error.status === 408 || error.status >= 500
          || detail?.code === 'request_pending') {
          this.previewConnectionNotice.set("The connection was interrupted. We're checking your preview's status.");
          this.recoverPreview(false);
        } else {
          const quota = ['verification_required', 'daily_limit', 'network_daily_limit', 'network_rate_limit'].includes(detail?.code);
          const reset = detail?.resets_at ? ` Resets ${new Date(detail.resets_at).toLocaleString()}.` : '';
          this.verificationRequired.set(detail?.code === 'verification_required');
          this.handlePreviewError(quota ? (this.verificationRequired() ? 'Verify your email for more previews.' : 'Preview allowance reached.') + reset
            : "We couldn't create your preview. Your photo is still here. Please try again.");
          this.preview.set(previousPreview);
          this.selectedPreview.set(previousSelected);
          this.previewDirty.set(previousDirty);
          this.stage.set(previousPreview ? 'ready' : 'config_ready');
        }
        return of(null);
      })
    ).subscribe(preview => {
      this.recoveringRequest.set(false);
      if (preview && !this.destroyed) this.handlePreviewResponse(preview);
    });
  }

  recoverPreview(deliberate = true) {
    if (this.recoveringRequest()) return;
    if (deliberate) this.funnel.track('preview_retry_clicked', { stage: 'generation', job_id: this.preview()?.preview_set_id });
    const preview = this.preview();
    if (preview) {
      this.previewPollStartedAt = Date.now();
      this.schedulePreviewPoll(preview.preview_set_id, 0);
      return;
    }
    if (!this.pendingRequest) return;
    this.recoveringRequest.set(true);
    this.api.previewRequest(this.pendingRequest.requestId).pipe(timeout(15_000), catchError(error => {
      if (error.status === 410) this.handlePreviewError("We couldn't create your preview. Your photo is still here. Please try again.");
      else {
        this.requestNotFound.set(error.status === 404);
        this.previewConnectionNotice.set(error.status === 404
          ? 'We have not found your request yet. Retry the connection to send the same request safely.'
          : "The connection was interrupted. We're checking your preview's status. Use Check preview status to reconnect.");
      }
      return of(null);
    })).subscribe(result => {
      this.recoveringRequest.set(false);
      if (result && !this.destroyed) this.handlePreviewResponse(result);
    });
  }

  resendPreviewRequest() {
    if (!this.requestNotFound() || this.recoveringRequest()) return;
    this.funnel.track('preview_retry_clicked', { stage: 'generation' });
    this.sendPreviewRequest();
  }

  private persistPendingRequest() {
    try { sessionStorage.setItem(PENDING_PREVIEW_KEY, JSON.stringify(this.pendingRequest)); } catch { /* In-memory recovery remains. */ }
  }

  private clearPendingRequest() {
    this.pendingRequest = null;
    this.requestNotFound.set(false);
    try { sessionStorage.removeItem(PENDING_PREVIEW_KEY); } catch { /* Storage is optional. */ }
  }

  private restorePendingRequest() {
    try {
      const value = JSON.parse(sessionStorage.getItem(PENDING_PREVIEW_KEY) || 'null');
      if (!value || typeof value.requestId !== 'string' || typeof value.uploadId !== 'string'
        || typeof value.style !== 'string' || !['neutral', 'female', 'male'].includes(value.presentation)
        || !Number.isFinite(value.startedAt)) return;
      this.pendingRequest = value;
      this.uploadId.set(value.uploadId);
      this.selectedStyle.set(value.style);
      this.selectedPresentation.set(value.presentation);
      this.stage.set('previewing');
      this.previewPollStartedAt = Date.now();
      this.previewConnectionNotice.set('Checking your existing preview.');
      this.scrollToGenerationState();
      this.recoverPreview(false); // Status only. Never replay generation on page load.
    } catch { /* Ignore invalid local state. */ }
  }

  private shouldKeepPreviewScreenAwake() {
    const stage = this.stage();
    // Returning from checkout can restore a partly finished set in the ready stage.
    const generating = stage === 'previewing'
      || (stage === 'ready' && ['queued', 'rendering'].includes(this.preview()?.status ?? ''));
    return generating && !this.destroyed && document.visibilityState === 'visible';
  }

  private async syncPreviewWakeLock() {
    if (!this.shouldKeepPreviewScreenAwake()) {
      this.releasePreviewWakeLock();
      return;
    }
    if (this.previewWakeLock || this.previewWakeLockPending || !navigator.wakeLock) {
      return;
    }
    this.previewWakeLockPending = true;
    try {
      const lock = await navigator.wakeLock.request('screen');
      // The request can finish after generation ends or the user leaves the page.
      if (!this.shouldKeepPreviewScreenAwake()) {
        await lock.release();
        return;
      }
      this.previewWakeLock = lock;
      lock.addEventListener('release', () => {
        if (this.previewWakeLock === lock) {
          this.previewWakeLock = null;
        }
      });
    } catch {
      // Unsupported policies and power-saving settings must not interrupt previews.
    } finally {
      this.previewWakeLockPending = false;
    }
  }

  private releasePreviewWakeLock() {
    const lock = this.previewWakeLock;
    this.previewWakeLock = null;
    if (lock) {
      void lock.release().catch(() => {
        // The browser may already have released the lock when the page was hidden.
      });
    }
  }

  private handlePreviewResponse(preview: PreviewResponse) {
    if (this.preview()?.preview_set_id !== preview.preview_set_id) {
      this.acceptedPreviewAt = this.pendingRequest?.acceptedAt ?? Date.now();
      if (this.pendingRequest) {
        this.pendingRequest.acceptedAt = this.acceptedPreviewAt;
        this.persistPendingRequest();
      }
    }
    setTimeout(() => { if (!this.destroyed) this.observeCurrentPreview(); });
    this.previewPollFailures = 0;
    this.previewConnectionNotice.set('');
    this.funnel.track('preview_started', { job_id: preview.preview_set_id, attempt_id: this.pendingRequest?.requestId, style: this.selectedStyle() }, preview.preview_set_id);
    const hadReadyPreview = this.readyPreviewImages().length > 0;
    this.preview.set(preview);
    this.ensureSelectedPreview(preview);
    const readyCount = this.readyPreviewImages().length;
    if (!hadReadyPreview && readyCount > 0 && this.stage() === 'previewing') {
      this.revealFirstReadyPreview(preview.preview_set_id);
    }
    this.updateProviderRetryCountdown(preview);
    if (preview.status === 'ready') {
      this.completePreview(preview);
      return;
    }
    if (preview.status === 'failed') {
      if (preview.images.length) {
        this.completePartialPreview(preview);
        return;
      }
      this.handlePreviewError("We couldn't create your preview. Your photo is still here. Please try again.");
      return;
    }
    this.schedulePreviewPoll(preview.preview_set_id);
  }

  private completePreview(preview: PreviewResponse) {
    this.clearPreviewPoll();
    this.clearProviderRetryCountdown();
    this.stopProgressMessages();
    if (!preview.images.length) {
      this.handlePreviewError('Preview rendering finished without images. Please try again.');
      return;
    }
    this.message.set('');
    this.preview.set(preview);
    this.previewDirty.set(false);
    this.lastRenderedStyle.set(this.selectedStyle());
    this.lastRenderedPresentation.set(this.selectedPresentation());
    this.ensureSelectedPreview(preview);
    this.sharePanel.set(null);
    this.stage.set('ready');
    this.clearPendingRequest();
  }

  private completePartialPreview(preview: PreviewResponse) {
    this.funnel.track('preview_failed', { job_id: preview.preview_set_id, stage: 'generation', reason: 'generation' }, `${preview.preview_set_id}:generation`);
    this.clearPendingRequest();
    this.clearPreviewPoll();
    this.clearProviderRetryCountdown();
    this.stopProgressMessages();
    this.message.set('');
    this.errorMessage.set('');
    this.renderErrorMessage.set('');
    this.preview.set(preview);
    this.previewDirty.set(false);
    this.lastRenderedStyle.set(this.selectedStyle());
    this.lastRenderedPresentation.set(this.selectedPresentation());
    const selected = this.selectedPreview();
    if (!selected || !preview.images.some((image) => image.id === selected.id)) {
      this.selectedPreview.set(
        preview.images.find((image) => image.selected && this.previewImageReady(image))
          ?? preview.images.find((image) => this.previewImageReady(image))
          ?? preview.images[0]
          ?? null,
      );
    }
    this.stage.set('ready');
  }

  private ensureSelectedPreview(preview: PreviewResponse) {
    if (!preview.images.length) {
      return;
    }
    const selected = this.selectedPreview();
    const refreshedSelection = selected
      ? preview.images.find((image) => image.id === selected.id)
      : null;
    if (refreshedSelection) {
      this.selectedPreview.set(refreshedSelection);
      return;
    }
    this.selectedPreview.set(
      preview.images.find((image) => image.selected && this.previewImageReady(image))
        ?? preview.images.find((image) => this.previewImageReady(image))
        ?? preview.images[0]
        ?? null,
    );
  }

  private schedulePreviewUrlRefresh() {
    const previewSetId = this.preview()?.preview_set_id;
    if (!previewSetId || this.previewUrlRefreshInFlight || this.previewUrlRefreshTimer) {
      return;
    }
    this.previewUrlRefreshTimer = setTimeout(() => {
      this.previewUrlRefreshTimer = null;
      this.refreshPreviewUrls(previewSetId);
    }, 250);
  }

  private refreshPreviewUrls(previewSetId: string) {
    this.previewUrlRefreshInFlight = true;
    this.api.previewSet(previewSetId).pipe(
      catchError(() => of(null))
    ).subscribe((preview) => {
      this.previewUrlRefreshInFlight = false;
      if (!preview) {
        return;
      }
      this.handlePreviewResponse(preview);
    });
  }

  private resumePreviewPoll() {
    if (this.stage() === 'previewing' && !this.preview() && this.pendingRequest) this.recoverPreview(false);
    const preview = this.preview();
    if (this.previewPollFailures && preview && ['queued', 'rendering'].includes(preview.status)
      && ['previewing', 'ready'].includes(this.stage()) && !this.destroyed) {
      this.schedulePreviewPoll(preview.preview_set_id, 0);
    }
  }

  private schedulePreviewPoll(previewSetId: string, immediateDelay?: number) {
    this.clearPreviewPoll();
    if (this.destroyed || this.preview()?.preview_set_id !== previewSetId) return;
    const elapsed = Date.now() - this.previewPollStartedAt;
    if (elapsed > PREVIEW_POLL_TIMEOUT_MS) {
      this.previewConnectionNotice.set('Your preview is still pending. Check its status to continue waiting.');
      return;
    }
    const retryDelay = Math.min(10_000, 2_000 * 2 ** Math.min(this.previewPollFailures, 3));
    const delay = immediateDelay ?? Math.max(elapsed < 60_000 ? 2_000 : 5_000, retryDelay);
    this.previewPollTimer = setTimeout(() => {
      this.previewPollTimer = null;
      this.previewPollRequest = this.api.previewSet(previewSetId).pipe(
        timeout(15_000),
        catchError((error) => {
          const status = error?.status;
          if (error instanceof TimeoutError || status === 0 || status === 408 || status === 429
            || (status >= 500 && status <= 599)) {
            this.previewPollFailures++;
            this.previewConnectionNotice.set("The connection was interrupted. We're checking your preview's status.");
            this.schedulePreviewPoll(previewSetId);
          } else {
            this.previewConnectionNotice.set('We could not check your preview. Check its status again to recover the existing request.');
          }
          return of(null);
        })
      ).subscribe((preview) => {
        if (!preview) {
          return;
        }
        this.handlePreviewResponse(preview);
      });
    }, delay);
  }

  private handlePreviewError(message: string) {
    this.funnel.track('preview_failed', { job_id: this.preview()?.preview_set_id, attempt_id: this.pendingRequest?.requestId, stage: 'generation', reason: 'generation' }, this.pendingRequest?.requestId);
    this.clearPendingRequest();
    this.previewConnectionNotice.set('');
    this.clearPreviewPoll();
    this.clearProviderRetryCountdown();
    this.stopProgressMessages();
    this.message.set('');
    this.errorMessage.set(message);
    this.renderErrorMessage.set(this.verificationRequired() ? '' : message);
    this.stage.set(this.uploadId() ? 'config_ready' : 'idle');
    this.scrollToGenerationState();
  }

  private startCheckout(image: PreviewImageOut) {
    this.stage.set('checkout');
    this.startProgressMessages(this.checkoutProgressMessages);
    this.errorMessage.set('');
    this.api.checkoutHd(image.id).pipe(
      catchError((error) => {
        this.stopProgressMessages();
        this.stage.set('ready');
        this.errorMessage.set(this.errorText(error, 'Checkout failed. Try again.'));
        return of(null);
      })
    ).subscribe((checkout) => {
      if (!checkout) {
        return;
      }
      this.stopProgressMessages();
      this.finishCheckout(checkout);
    });
  }

  private startPrintPackageCheckout(image: PreviewImageOut, sku: string) {
    this.stage.set('checkout');
    this.startProgressMessages([
      'Opening secure print checkout...',
      'Preparing your print package...',
      'Collecting shipping details securely...'
    ]);
    this.errorMessage.set('');
    this.api.checkoutPrintPackage(image.id, sku).pipe(
      catchError((error) => {
        this.stopProgressMessages();
        this.stage.set('ready');
        this.errorMessage.set(this.errorText(error, 'Print checkout failed. Try again.'));
        return of(null);
      })
    ).subscribe((checkout) => {
      if (!checkout) {
        return;
      }
      this.stopProgressMessages();
      this.finishCheckout(checkout);
    });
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
        this.persistCheckoutReturnState();
        window.location.href = checkoutUrl;
        return;
      }
    }
    this.router.navigateByUrl(`/order-success/${checkout.order_id}`);
  }

  private resetPreviewState() {
    this.clearPendingRequest();
    this.verificationRequired.set(false);
    this.displayObserver?.disconnect();
    this.previewConnectionNotice.set('');
    this.previewPollFailures = 0;
    this.clearCheckoutReturnState();
    this.clearPreviewReveal();
    this.clearPreviewPoll();
    this.clearPreviewUrlRefresh();
    this.clearProviderRetryCountdown();
    this.stopProgressMessages();
    this.clearUploadPreview();
    this.uploadId.set(null);
    this.uploadConfirmation.set('');
    this.fileName.set('');
    this.preview.set(null);
    this.previewDirty.set(false);
    this.selectedPreview.set(null);
    this.unavailablePreviewImageUrls.set({});
    this.refreshedPreviewImageUrls.clear();
    this.sharePanel.set(null);
    this.sharingImageId.set(null);
    this.shareFiles.clear();
    this.lastRenderedStyle.set(null);
    this.lastRenderedPresentation.set(null);
    this.errorMessage.set('');
    this.renderErrorMessage.set('');
    this.message.set('');
    this.stage.set('idle');
  }

  private setUploadPreview(file: File) {
    this.clearUploadPreview();
    this.uploadPreviewObjectUrl = URL.createObjectURL(file);
    this.uploadPreviewUrl.set(this.uploadPreviewObjectUrl);
  }

  private clearUploadPreview() {
    if (this.uploadPreviewObjectUrl) {
      URL.revokeObjectURL(this.uploadPreviewObjectUrl);
      this.uploadPreviewObjectUrl = null;
    }
    this.uploadPreviewUrl.set(null);
  }

  private fail(message: string) {
    this.clearPreviewPoll();
    this.clearProviderRetryCountdown();
    this.stopProgressMessages();
    this.errorMessage.set(message);
    this.message.set('');
    this.stage.set(this.uploadId() ? 'config_ready' : 'idle');
  }

  private uploadErrorText(error: unknown): string {
    const response = error as { status?: number; error?: { detail?: { validation?: { reasons?: unknown } } } } | null;
    const reasons = response?.error?.detail?.validation?.reasons;
    if (error instanceof TimeoutError || response?.status === 0) {
      return 'Your photo could not finish uploading. Check your connection, then choose the photo again to retry.';
    }
    if (response?.status === 413) {
      return 'This photo file is too large to upload. Choose a smaller JPG, PNG, or WEBP file and try again.';
    }
    if ((response?.status ?? 0) >= 500) {
      return 'We could not check your photo right now. Please wait a moment, then choose the photo again to retry.';
    }
    // Only known local categories become public copy. Provider text is never echoed.
    if (Array.isArray(reasons)) {
      const text = reasons.filter(reason => typeof reason === 'string').join(' ').toLowerCase();
      if (/megapixel/.test(text)) {
        const limit = text.match(/(\d+(?:\.\d+)?) megapixels/);
        return 'This photo is too large to process at full detail. ' + (limit ? `Choose a photo up to ${limit[1]} megapixels.` : 'Choose a smaller photo.');
      }
      if (/too large|size limit/.test(text)) return `This photo is too large. ${this.uploadLimitLabel()} Choose a smaller photo.`;
      if (/readable|decode|corrupt/.test(text)) return 'We could not read this photo. Choose another photo.';
      if (/jpg|png|webp|format|mime/.test(text)) return 'Choose a JPG, PNG, WEBP, or HEIC photo.';
      if (/too small|512/.test(text)) return 'Choose a clearer photo at least 512 pixels on each side.';
      if (/blur/.test(text)) return 'This photo looks blurry. Choose a clearer photo with the face visible.';
      if (/dog|animal|people|face|subject|center|occlu/.test(text)) return 'Choose a clear photo of one dog with the face visible. Avoid people covering your dog.';
    }
    return 'We could not upload this photo. Choose a JPG, PNG, or WEBP photo and try again.';
  }

  private uploadErrorReason(error: any): FunnelReason {
    if (error instanceof TimeoutError || error?.status === 0) return 'network';
    if (error?.status >= 500) return 'service';
    if (error?.status === 413) return 'size';
    const text = String(error?.error?.detail?.validation?.reasons ?? '').toLowerCase();
    if (/large|megapixel/.test(text)) return 'size';
    if (/jpg|png|webp|format|mime/.test(text)) return 'format';
    if (/readable|decode|corrupt/.test(text)) return 'unreadable';
    return 'subject';
  }

  private clearPreviewPoll() {
    this.previewPollRequest?.unsubscribe();
    this.previewPollRequest = null;
    if (this.previewPollTimer) {
      clearTimeout(this.previewPollTimer);
      this.previewPollTimer = null;
    }
  }

  private updateProviderRetryCountdown(preview: PreviewResponse) {
    if (
      preview.status === 'rendering'
      && preview.error_message
      && typeof preview.retry_after_seconds === 'number'
    ) {
      this.startProviderRetryCountdown('The image service is busy. Your preview will retry automatically.', preview.retry_after_seconds);
      return;
    }
    this.clearProviderRetryCountdown();
  }

  private startProviderRetryCountdown(notice: string, retryAfterSeconds: number) {
    this.clearProviderRetryCountdown();
    this.providerRetryNotice.set(notice);
    this.providerRetryCountdown.set(Math.max(0, Math.ceil(retryAfterSeconds)));
    this.providerRetryTimer = setInterval(() => {
      const current = this.providerRetryCountdown();
      if (current === null || current <= 0) {
        this.providerRetryCountdown.set(0);
        return;
      }
      this.providerRetryCountdown.set(current - 1);
    }, 1000);
  }

  private clearProviderRetryCountdown() {
    if (this.providerRetryTimer) {
      clearInterval(this.providerRetryTimer);
      this.providerRetryTimer = null;
    }
    this.providerRetryNotice.set('');
    this.providerRetryCountdown.set(null);
  }

  private clearPreviewUrlRefresh() {
    if (this.previewUrlRefreshTimer) {
      clearTimeout(this.previewUrlRefreshTimer);
      this.previewUrlRefreshTimer = null;
    }
  }

  private startProgressMessages(messages: string[]) {
    this.stopProgressMessages();
    let index = 0;
    this.message.set(messages[index]);
    this.progressTimer = setInterval(() => {
      index = (index + 1) % messages.length;
      this.message.set(messages[index]);
    }, 3600);
  }

  private stopProgressMessages() {
    if (this.progressTimer) {
      clearInterval(this.progressTimer);
      this.progressTimer = null;
    }
  }

  private errorText(error: unknown, fallback: string) {
    const httpError = error as { error?: unknown };
    const payload = httpError?.error as Record<string, unknown> | string | undefined;
    if (typeof payload === 'string') {
      return payload;
    }
    if (typeof payload === 'object' && payload !== null) {
      const detail = payload['detail'];
      if (typeof detail === 'string') {
        return detail;
      }
      if (Array.isArray(detail)) {
        const messages = detail
          .map((item) => {
            if (typeof item === 'string') {
              return item;
            }
            if (typeof item === 'object' && item !== null) {
              const msg = (item as Record<string, unknown>)['msg'];
              return typeof msg === 'string' ? msg : null;
            }
            return null;
          })
          .filter((item): item is string => !!item);
        if (messages.some((message) => message.includes('at least 6 characters'))) {
          return 'Enter the 6-digit code from your email.';
        }
        if (messages.length) {
          return messages.join(' ');
        }
      }
      const msg = payload['msg'];
      if (typeof msg === 'string') {
        return msg;
      }
    }
    return fallback;
  }

  private persistCheckoutReturnState() {
    const uploadId = this.uploadId();
    const preview = this.preview();
    if (!uploadId || !preview?.images.length) {
      this.clearCheckoutReturnState();
      return;
    }
    const state: CheckoutReturnState = {
      version: 1,
      createdAt: Date.now(),
      uploadId,
      fileName: this.fileName(),
      preview,
      selectedPreviewId: this.selectedPreview()?.id ?? null,
      selectedStyle: this.selectedStyle(),
      selectedPresentation: this.selectedPresentation(),
      lastRenderedStyle: this.lastRenderedStyle(),
      lastRenderedPresentation: this.lastRenderedPresentation(),
    };
    try {
      window.sessionStorage.setItem(CHECKOUT_RETURN_STATE_KEY, JSON.stringify(state));
    } catch {
      // Ignore storage failures and fall back to the current in-memory flow.
    }
  }

  private restoreCheckoutReturnState() {
    if (!['idle', 'checkout'].includes(this.stage())) {
      return;
    }
    const state = this.readCheckoutReturnState();
    if (!state) {
      return;
    }
    this.clearCheckoutReturnState();
    this.stopProgressMessages();
    this.clearPreviewPoll();
    this.clearProviderRetryCountdown();
    this.errorMessage.set('');
    this.renderErrorMessage.set('');
    this.message.set('');
    this.uploadId.set(state.uploadId);
    this.fileName.set(state.fileName);
    this.preview.set(state.preview);
    this.previewDirty.set(false);
    this.unavailablePreviewImageUrls.set({});
    this.refreshedPreviewImageUrls.clear();
    this.sharePanel.set(null);
    this.sharingImageId.set(null);
    this.shareFiles.clear();
    this.selectedStyle.set(state.selectedStyle);
    this.selectedPresentation.set(state.selectedPresentation);
    this.lastRenderedStyle.set(state.lastRenderedStyle);
    this.lastRenderedPresentation.set(state.lastRenderedPresentation);

    const styleIndex = this.styles().findIndex((style) => style.key === state.selectedStyle);
    if (styleIndex >= 0) {
      this.selectedStyleIndex.set(styleIndex);
    }

    const preview = state.preview;
    const selectedPreview = preview?.images.find((image) => image.id === state.selectedPreviewId)
      ?? preview?.images.find((image) => image.selected && this.previewImageReady(image))
      ?? preview?.images.find((image) => this.previewImageReady(image))
      ?? preview?.images[0]
      ?? null;
    this.selectedPreview.set(selectedPreview);

    if (preview?.images.length) {
      this.stage.set('ready');
      this.schedulePreviewUrlRefresh();
      if (preview.status === 'rendering') {
        this.previewPollStartedAt = Date.now();
        this.schedulePreviewPoll(preview.preview_set_id);
      }
      return;
    }

    this.stage.set(state.uploadId ? 'config_ready' : 'idle');
  }

  private readCheckoutReturnState(): CheckoutReturnState | null {
    try {
      const raw = window.sessionStorage.getItem(CHECKOUT_RETURN_STATE_KEY);
      if (!raw) {
        return null;
      }
      const parsed = JSON.parse(raw) as Partial<CheckoutReturnState>;
      if (parsed.version !== 1 || typeof parsed.createdAt !== 'number') {
        this.clearCheckoutReturnState();
        return null;
      }
      if (Date.now() - parsed.createdAt > CHECKOUT_RETURN_STATE_MAX_AGE_MS) {
        this.clearCheckoutReturnState();
        return null;
      }
      if (
        typeof parsed.uploadId !== 'string'
        || typeof parsed.fileName !== 'string'
        || typeof parsed.selectedStyle !== 'string'
        || !this.isPresentation(parsed.selectedPresentation)
      ) {
        this.clearCheckoutReturnState();
        return null;
      }
      return {
        version: 1,
        createdAt: parsed.createdAt,
        uploadId: parsed.uploadId,
        fileName: parsed.fileName,
        preview: this.isPreviewResponse(parsed.preview) ? parsed.preview : null,
        selectedPreviewId: typeof parsed.selectedPreviewId === 'string' ? parsed.selectedPreviewId : null,
        selectedStyle: parsed.selectedStyle,
        selectedPresentation: parsed.selectedPresentation,
        lastRenderedStyle: typeof parsed.lastRenderedStyle === 'string' ? parsed.lastRenderedStyle : null,
        lastRenderedPresentation: this.isPresentation(parsed.lastRenderedPresentation)
          ? parsed.lastRenderedPresentation
          : null,
      };
    } catch {
      this.clearCheckoutReturnState();
      return null;
    }
  }

  private clearCheckoutReturnState() {
    try {
      window.sessionStorage.removeItem(CHECKOUT_RETURN_STATE_KEY);
    } catch {
      // Ignore storage failures and keep the current in-memory flow.
    }
  }

  private isHistoryNavigation(event?: PageTransitionEvent) {
    if (event?.persisted) {
      return true;
    }
    const navigationEntry = window.performance.getEntriesByType('navigation')[0] as PerformanceNavigationTiming | undefined;
    return navigationEntry?.type === 'back_forward';
  }

  private isPresentation(value: unknown): value is PetPresentation {
    return value === 'neutral' || value === 'female' || value === 'male';
  }

  private isPreviewResponse(value: unknown): value is PreviewResponse {
    if (typeof value !== 'object' || value === null) {
      return false;
    }
    const preview = value as Partial<PreviewResponse>;
    return typeof preview.preview_set_id === 'string'
      && typeof preview.status === 'string'
      && this.isPresentation(preview.presentation)
      && Array.isArray(preview.images);
  }

  private async openNativeImageShare(shareUrl: string, imageUrl: string, showFallbackMessage: boolean) {
    const cachedFile = this.shareFiles.get(imageUrl);
    if (cachedFile) {
      await this.nativeShareFile(shareUrl, cachedFile, showFallbackMessage);
      return;
    }
    const navigatorWithShare = navigator as Navigator & {
      share?: (data: ShareData) => Promise<void>;
    };
    if (!navigatorWithShare.share) {
      if (showFallbackMessage) {
        this.updateShareStatus('Image sharing is not available in this browser.');
      }
      return;
    }
    try {
      const file = await this.fetchShareFile(imageUrl);
      await this.nativeShareFile(shareUrl, file, showFallbackMessage);
    } catch (error) {
      if ((error as { name?: string })?.name !== 'AbortError') {
        this.updateShareStatus('Image sharing failed. Try again.');
      }
    }
  }

  private async nativeShareFile(shareUrl: string, file: File, showFallbackMessage: boolean) {
    const navigatorWithShare = navigator as Navigator & {
      canShare?: (data: ShareData) => boolean;
      share?: (data: ShareData) => Promise<void>;
    };
    if (!navigatorWithShare.share) {
      if (showFallbackMessage) {
        this.updateShareStatus('Image sharing is not available in this browser.');
      }
      return;
    }
    try {
      const fileShareData: ShareData = {
        files: [file],
        title: 'Dog portrait preview',
        text: this.shareText()
      };
      if (navigatorWithShare.canShare?.(fileShareData)) {
        await navigatorWithShare.share(fileShareData);
        return;
      }
      if (showFallbackMessage) {
        this.updateShareStatus('This browser can share a link, but not the image file. Try a mobile browser share sheet.');
      }
      await navigatorWithShare.share({
        title: 'Dog portrait preview',
        text: this.shareText(),
        url: this.sharePanel()?.imageUrl ?? shareUrl
      });
    } catch (error) {
      if ((error as { name?: string })?.name !== 'AbortError') {
        this.updateShareStatus('Image sharing failed. Try again.');
      }
    }
  }

  private prefetchShareImage(imageUrl: string) {
    if (this.shareFiles.has(imageUrl)) {
      return;
    }
    this.fetchShareFile(imageUrl).catch(() => {
      // The explicit Share image button will show a user-facing fallback if this fails again.
    });
  }

  private async fetchShareFile(imageUrl: string) {
    const response = await fetch(imageUrl);
    if (!response.ok) {
      throw new Error('image_fetch_failed');
    }
    const blob = await response.blob();
    const file = new File([blob], 'dog-portrait-preview.jpg', { type: blob.type || 'image/jpeg' });
    this.shareFiles.set(imageUrl, file);
    return file;
  }

  private shareText() {
    return previewPortraitShareText();
  }

  private updateShareStatus(copyStatus: string) {
    const panel = this.sharePanel();
    if (panel) {
      this.sharePanel.set({ ...panel, copyStatus });
    } else {
      this.errorMessage.set(copyStatus);
    }
  }

  private scrollToGenerationState() {
    setTimeout(() => {
      if (this.destroyed) return;
      if (this.verificationRequired()) {
        const step = this.verificationStep?.nativeElement;
        step?.scrollIntoView({ behavior: 'instant', block: 'center' });
        step?.querySelector('input')?.focus({ preventScroll: true });
        return;
      }
      const behavior = window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth';
      this.generationState?.nativeElement.scrollIntoView({ behavior, block: 'center' });
    });
  }

  private clearPreviewReveal() {
    if (this.previewRevealTimer !== null) {
      clearTimeout(this.previewRevealTimer);
      this.previewRevealTimer = null;
    }
  }

  private revealFirstReadyPreview(previewSetId: string) {
    this.clearPreviewReveal();
    // Wait for Angular to replace the loading state with the portrait. Later
    // polls must leave the user's scroll position and chosen portrait alone.
    this.previewRevealTimer = setTimeout(() => {
      this.previewRevealTimer = null;
      if (this.preview()?.preview_set_id !== previewSetId || this.previewDirty() || this.stage() === 'checkout') {
        return;
      }
      this.previewFrame?.nativeElement.scrollIntoView({ behavior: 'instant', block: 'start' });
    });
  }
}
