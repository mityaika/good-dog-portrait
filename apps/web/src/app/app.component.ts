import { Component, OnInit } from '@angular/core';
import { NgIf } from '@angular/common';
import { RouterLink, RouterOutlet } from '@angular/router';
import { ApiService } from './services/api.service';
import { SupportService } from './services/support.service';
import { SupportWidgetComponent } from './support-widget.component';
import { isTestBrowser } from './services/test-browser';

@Component({
  selector: 'app-root',
  standalone: true,
  imports: [NgIf, RouterOutlet, RouterLink, SupportWidgetComponent],
  template: `
    <aside *ngIf="testBrowser" role="status" class="test-browser-banner">
      Test browser: visits, uploads, and previews are excluded from customer analytics.
      <a href="/test-browser">Manage preference</a>
    </aside>
    <header class="topbar">
      <a routerLink="/" class="brand">{{ api.brandName() }}</a>
      <nav class="primary-nav">
        <a routerLink="/">Studio</a>
        <div class="account-menu">
          <button
            type="button"
            class="account-trigger"
            aria-label="Account menu"
            [attr.aria-expanded]="accountMenuOpen"
            (click)="accountMenuOpen = !accountMenuOpen"
          >
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="M12 12.2a4 4 0 1 0 0-8 4 4 0 0 0 0 8Z"></path>
              <path d="M4.8 20.2a7.2 7.2 0 0 1 14.4 0"></path>
            </svg>
          </button>
          <div class="account-popover" *ngIf="accountMenuOpen">
            <a routerLink="/gallery" (click)="accountMenuOpen = false">
              My Gallery
            </a>
            <button type="button" (click)="openSupport(); accountMenuOpen = false">
              Support
            </button>
          </div>
        </div>
      </nav>
    </header>
    <router-outlet />
    <footer class="site-footer">
      <div>
        <strong>{{ api.brandName() }}</strong>
        <span>AI dog portraits from one favorite photo.</span>
      </div>
      <nav aria-label="Legal and support links">
        <a routerLink="/privacy">Privacy</a>
        <a routerLink="/terms">Terms</a>
        <a routerLink="/remake-policy">Remake Policy</a>
        <button type="button" (click)="openSupport()">Support</button>
      </nav>
    </footer>
    <app-support-widget />
  `
})
export class AppComponent implements OnInit {
  readonly testBrowser = isTestBrowser();
  accountMenuOpen = false;

  constructor(
    public readonly api: ApiService,
    private readonly support: SupportService
  ) {}

  ngOnInit() {
    this.api.loadPublicConfig();
  }

  protected openSupport() {
    this.support.open();
  }
}
