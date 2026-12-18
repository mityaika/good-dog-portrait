import { NgIf } from '@angular/common';
import { Component } from '@angular/core';
import { isTestBrowser, setTestBrowser } from '../services/test-browser';

@Component({
  selector: 'app-test-browser-page',
  standalone: true,
  imports: [NgIf],
  template: `
    <main class="narrow-page">
      <section class="section-heading">
        <h1>Browser analytics preference</h1>
        <p *ngIf="excluded">This browser is marked for test traffic.</p>
        <p *ngIf="!excluded">This browser is unmarked. Session recording stays off in this demo.</p>
        <p>Exclude your own visits, uploads, and previews, even when signed out.
          Open this page once in each browser or device you use for testing.</p>
        <p>The preference lasts up to one year. Clearing site cookies or using a private window resets it.</p>
        <button class="primary" type="button" (click)="toggle()">
          {{ excluded ? 'Include this browser again' : 'Exclude this browser' }}
        </button>
        <p role="alert" *ngIf="error">Your browser did not save the preference. Allow site cookies and try again.</p>
        <p><a class="button-link secondary" href="/">Back to studio</a></p>
      </section>
    </main>
  `
})
export class TestBrowserPageComponent {
  readonly excluded = isTestBrowser();
  error = false;

  toggle(): void {
    if (!setTestBrowser(!this.excluded)) {
      this.error = true;
      return;
    }
    // A full navigation applies the server's cache preference too.
    location.assign('/test-browser');
  }
}
