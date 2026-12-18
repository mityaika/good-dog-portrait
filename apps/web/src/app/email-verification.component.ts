import { NgIf } from '@angular/common';
import { Component, EventEmitter, Input, Output, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { finalize } from 'rxjs';
import { ApiService } from './services/api.service';

@Component({
  selector: 'app-email-verification', standalone: true, imports: [NgIf, FormsModule],
  template: `
    <form data-private (ngSubmit)="step() === 'email' ? sendCode() : verifyCode()">
      <label *ngIf="step() === 'email'">Email
        <input type="email" name="email" [(ngModel)]="email" autocomplete="email" required>
      </label>
      <label *ngIf="step() === 'code'">Paste 6-digit code
        <input type="text" name="code" [(ngModel)]="code" maxlength="6" inputmode="numeric"
          autocomplete="one-time-code" pattern="[0-9]{6}" placeholder="123456" required>
      </label>
      <p class="dev-code" *ngIf="devCode()">Development code: {{ devCode() }}</p>
      <p class="error" role="alert" *ngIf="error()">{{ error() }}</p>
      <button type="submit" class="primary" [disabled]="busy()">{{ step() === 'email' ? 'Send code' : verifiedLabel }}</button>
      <button type="button" *ngIf="step() === 'code'" [disabled]="busy()" (click)="step.set('email')">Use another email</button>
    </form>
  `
})
export class EmailVerificationComponent {
  @Input() verifiedLabel = 'Verify email';
  @Output() verified = new EventEmitter<void>();
  email = '';
  code = '';
  step = signal<'email' | 'code'>('email');
  devCode = signal<string | null>(null);
  error = signal('');
  busy = signal(false);

  constructor(private readonly api: ApiService) {}

  sendCode() {
    this.error.set(''); this.busy.set(true);
    this.api.startAuth(this.email).pipe(finalize(() => this.busy.set(false))).subscribe({
      next: response => { this.devCode.set(response.dev_code ?? null); this.step.set('code'); },
      error: () => this.error.set('Could not send the code. Please wait a moment and try again.')
    });
  }

  verifyCode() {
    if (!/^\d{6}$/.test(this.code.trim())) { this.error.set('Enter the 6-digit code from your email.'); return; }
    this.error.set(''); this.busy.set(true);
    this.api.verifyAuth(this.email, this.code.trim()).pipe(finalize(() => this.busy.set(false))).subscribe({
      next: response => { this.api.rememberCsrf(response.csrf_token); this.verified.emit(); },
      error: () => this.error.set('Could not verify the code. Check it or request a new one.')
    });
  }
}
