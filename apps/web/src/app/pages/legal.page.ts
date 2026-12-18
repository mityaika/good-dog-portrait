import { AsyncPipe, NgFor, NgIf } from '@angular/common';
import { Component } from '@angular/core';
import { ActivatedRoute, RouterLink } from '@angular/router';
import { map, Observable } from 'rxjs';

type LegalPageKey = 'privacy' | 'terms' | 'remake';

type LegalSection = {
  heading: string;
  paragraphs?: string[];
  items?: string[];
};

type LegalPage = {
  title: string;
  eyebrow: string;
  lastUpdated: string;
  intro: string[];
  sections: LegalSection[];
};

const LAST_UPDATED = 'April 28, 2026';

const LEGAL_PAGES: Record<LegalPageKey, LegalPage> = {
  privacy: {
    title: 'Privacy Policy',
    eyebrow: 'Privacy',
    lastUpdated: LAST_UPDATED,
    intro: [
      'Good Dog Portrait turns one dog photo into preview portraits and optional paid HD digital downloads.',
      'This policy explains what we collect, how we use it, and how to contact support.'
    ],
    sections: [
      {
        heading: 'Information We Collect',
        items: [
          'Uploaded dog photos, prepared image copies, generated previews, watermarked shared previews, and paid HD portraits.',
          'Email address, gallery sign-in code activity, session cookies, checkout verification tokens, and order status.',
          'Stripe checkout identifiers, payment status, promo-code status, and receipt/delivery metadata. We do not store full card numbers.',
          'Support messages, order help requests, browser/device details, IP address, logs, and security events.'
        ]
      },
      {
        heading: 'How We Use Information',
        items: [
          'Validate that an upload contains one dog and is suitable for portrait generation.',
          'Create previews and HD portraits, operate checkout, deliver downloads, maintain gallery access, and send service emails.',
          'Troubleshoot generation or payment issues, prevent abuse or fraud, improve reliability, and respond to support requests.',
          'Maintain public-by-link preview share pages only when a user chooses to share a watermarked preview.'
        ]
      },
      {
        heading: 'Service Providers',
        paragraphs: [
          'We use service providers to operate the product, including AI generation and validation providers such as OpenAI or similar providers, Stripe for payments, email providers for sign-in and delivery messages, Cloudflare/R2 or S3-compatible storage, hosting, logging, and security tooling.',
          'These providers process information for the services they provide to us. Stripe handles payment details directly.'
        ]
      },
      {
        heading: 'Sharing And Marketing Use',
        items: [
          'We do not use customer uploads, previews, or final portraits in marketing, public samples, ads, or galleries unless the customer explicitly opts in.',
          'Shared preview links are public-by-link. Anyone with the link may view the watermarked preview image and share page.',
          'Paid HD files, source uploads, emails, orders, and private gallery data are not exposed through public share links.'
        ]
      },
      {
        heading: 'Retention And Deletion',
        paragraphs: [
          'We keep uploads, previews, orders, and final portraits as needed to provide gallery access, downloads, customer support, fraud prevention, legal compliance, and operational backups.',
          'You may request access, correction, deletion, or export of your information through support. We may need to keep limited records where required for payment, tax, security, dispute, or legal reasons.'
        ]
      },
      {
        heading: 'Your Rights And Choices',
        paragraphs: [
          'Depending on where you live, you may have rights to know, access, correct, delete, or limit certain uses of personal information. We will not discriminate against you for exercising privacy rights.',
          'The service is not intended for children under 13. Minors should use the service only with a parent or guardian.'
        ]
      }
    ]
  },
  terms: {
    title: 'Terms of Use',
    eyebrow: 'Terms',
    lastUpdated: LAST_UPDATED,
    intro: [
      'These Terms govern your use of Good Dog Portrait.',
      'If you have questions, contact support before purchasing.'
    ],
    sections: [
      {
        heading: 'Using The Service',
        items: [
          'The launch service is for one dog per upload. Cats, people, multiple pets, and non-dog images are not supported yet.',
          'You must own the uploaded photo or have permission to use it.',
          'You may not upload unlawful, harmful, infringing, abusive, or misleading content.'
        ]
      },
      {
        heading: 'AI Portrait Results',
        paragraphs: [
          'AI-generated portraits can vary. Style cards, sample breeds, and carousel images are examples only; the generated output may not exactly match a sample.',
          'Free previews are low-resolution and watermarked. You may share them, but you may not remove, obscure, or crop out preview watermarks for reuse.'
        ]
      },
      {
        heading: 'Rights And Licenses',
        items: [
          'You keep your rights in photos you upload.',
          'You grant Good Dog Portrait the limited license needed to receive uploads, validate photos, generate portraits, store results, deliver downloads, provide support, prevent abuse, and operate public preview links you choose to create.',
          'We do not use your private uploads, previews, or final portraits for marketing unless you explicitly opt in.'
        ]
      },
      {
        heading: 'Paid HD Downloads',
        paragraphs: [
          'A paid HD download grants you personal, non-commercial use of the delivered portrait, including saving it, sharing it socially, gifting it, and printing it for personal display.',
          'Resale, merchandise, commercial advertising, trademark use, or implying endorsement by Good Dog Portrait requires written permission.'
        ]
      },
      {
        heading: 'Custom Portrait Remakes',
        paragraphs: [
          'Each portrait is custom-made and is not refundable once production begins, except where required by law.',
          'If there is a clear issue with your portrait or print order, contact support and we will review it for a corrected remake or other required remedy.',
          'Remakes are not unlimited and are intended for clear portrait quality issues, print quality issues, damaged delivery, wrong items, or delivery failures.'
        ]
      },
      {
        heading: 'Checkout And Delivery',
        paragraphs: [
          'Stripe hosts checkout and may collect email, payment details, taxes, and promo-code information. We unlock and render the HD portrait after payment is confirmed or Stripe reports that no payment is required for a valid promotion.',
          'Downloads may be delivered through your order page, gallery, or a signed link sent by email. Signed links may expire and can be reissued through support.'
        ]
      },
      {
        heading: 'Disclaimers And Limits',
        paragraphs: [
          'The service is provided as available. We work to keep it reliable, but generation, checkout, email, hosting, storage, or third-party provider interruptions may occur.',
          'Where legally allowed, our total liability for a claim is limited to the amount you paid for the affected order.'
        ]
      }
    ]
  },
  remake: {
    title: 'Custom Portrait & Remake Policy',
    eyebrow: 'Remake Policy',
    lastUpdated: LAST_UPDATED,
    intro: [
      'Good Dog Portrait creates custom portraits from the photo and preview you choose.',
      'This policy explains when support can review an order for a remake, replacement, store credit, or another required remedy.'
    ],
    sections: [
      {
        heading: 'Custom Orders',
        paragraphs: [
          'Each portrait is custom-made and is not refundable once production begins, except where required by law.',
          'Production begins when we start preparing, rendering, printing, or fulfilling the purchased portrait or print order.'
        ]
      },
      {
        heading: 'When To Contact Support',
        paragraphs: [
          'If there is a clear issue with your portrait or print order, contact support with your checkout email, order link, and a short description of the issue.'
        ],
        items: [
          'A generated portrait has a clear quality issue.',
          'A print has a clear print quality issue or arrives damaged.',
          'You received the wrong item.',
          'We failed to deliver the purchased product.'
        ]
      },
      {
        heading: 'How We Review',
        paragraphs: [
          'After review, we may provide a corrected remake, replacement, store credit, or another legally required remedy.',
          'Remakes are not unlimited and are approved only for clear issues with the portrait, print, delivery, or fulfillment.'
        ]
      },
      {
        heading: 'What Is Not Covered',
        items: [
          'Change of mind after purchase.',
          'Subjective style preference after preview approval.',
          'Issues caused by a low-quality uploaded photo, including heavy blur, bad lighting, blocked faces, screenshots, or photos that do not clearly show one dog.'
        ]
      }
    ]
  }
};

@Component({
  selector: 'app-legal-page',
  standalone: true,
  imports: [AsyncPipe, NgFor, NgIf, RouterLink],
  template: `
    <main class="legal-page narrow-page" *ngIf="page$ | async as page">
      <section class="legal-hero">
        <p class="eyebrow">{{ page.eyebrow }}</p>
        <h1>{{ page.title }}</h1>
        <p class="legal-updated">Last updated: {{ page.lastUpdated }}</p>
        <p *ngFor="let paragraph of page.intro">{{ paragraph }}</p>
      </section>

      <section class="legal-card">
        <article class="legal-section" *ngFor="let section of page.sections">
          <h2>{{ section.heading }}</h2>
          <p *ngFor="let paragraph of section.paragraphs">{{ paragraph }}</p>
          <ul *ngIf="section.items?.length">
            <li *ngFor="let item of section.items">{{ item }}</li>
          </ul>
        </article>
      </section>

      <nav class="legal-page-links" aria-label="Legal pages">
        <a routerLink="/privacy">Privacy</a>
        <a routerLink="/terms">Terms</a>
        <a routerLink="/remake-policy">Remake Policy</a>
      </nav>
    </main>
  `
})
export class LegalPageComponent {
  readonly page$: Observable<LegalPage>;

  constructor(private readonly route: ActivatedRoute) {
    this.page$ = this.route.data.pipe(
      map((data) => LEGAL_PAGES[(data['page'] as LegalPageKey | undefined) ?? 'privacy'])
    );
  }
}
