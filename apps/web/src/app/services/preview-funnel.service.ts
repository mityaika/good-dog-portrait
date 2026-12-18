import { Injectable } from '@angular/core';
import { AnalyticsService } from './analytics.service';
import { isTestBrowser, isTestBrowserSettings } from './test-browser';

export type FunnelEvent = 'landing_viewed' | 'upload_opened' | 'photo_selected' | 'photo_accepted'
  | 'photo_rejected' | 'preview_started' | 'preview_displayed' | 'preview_failed' | 'preview_retry_clicked';
export type FunnelReason = 'format' | 'size' | 'unreadable' | 'subject' | 'network' | 'service' | 'generation' | 'delivery';
type Properties = {
  attempt_id?: string; job_id?: string; style?: string; entry_point?: 'hero' | 'uploader';
  stage?: 'upload' | 'generation' | 'delivery'; reason?: FunnelReason; elapsed_ms?: number;
};

@Injectable({ providedIn: 'root' })
export class PreviewFunnelService {
  private seen = new Set<string>();
  constructor(private readonly analytics: AnalyticsService) {}

  track(event: FunnelEvent, properties: Properties = {}, onceKey?: string) {
    // Only opaque attempt/job IDs
    // and this bounded property schema are supplied by the portrait flow.
    try {
      if (isTestBrowser() || isTestBrowserSettings()) return;
      const key = onceKey ? `gdp.funnel.${event}.${onceKey}` : null;
      if (key && this.seen.has(key)) return;
      if (key) {
        let recordedAt = 0;
        try { recordedAt = Number(sessionStorage.getItem(key)); } catch { /* Memory fallback. */ }
        if (recordedAt && (event !== 'landing_viewed' || Date.now() - recordedAt < 30 * 60 * 1000)) return;
        this.seen.add(key);
        try { sessionStorage.setItem(key, String(Date.now())); } catch { /* Memory fallback. */ }
      }
      this.analytics.track(event, { ...properties, device: matchMedia('(max-width: 679px)').matches ? 'phone' : 'desktop' });
    } catch { /* Analytics and browser storage are optional. */ }
  }
}
