import { Injectable, signal } from '@angular/core';
import { SupportTopic } from '../models';

export interface SupportContext {
  topic?: SupportTopic;
  orderId?: string | null;
  pageUrl?: string | null;
}

@Injectable({ providedIn: 'root' })
export class SupportService {
  isOpen = signal(false);
  context = signal<SupportContext>({});

  open(context: SupportContext = {}) {
    this.context.set({
      pageUrl: this.currentPageUrl(),
      ...context
    });
    this.isOpen.set(true);
  }

  close() {
    this.isOpen.set(false);
  }

  private currentPageUrl() {
    return typeof window === 'undefined' ? null : window.location.href;
  }
}
