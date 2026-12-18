import { Injectable } from '@angular/core';

const SAFE_HEADERS = new Set(['content-type', 'content-length']);

@Injectable({ providedIn: 'root' })
export class AnalyticsService {
  track(name: string, _properties?: Record<string, string | number | boolean | null | undefined>): void {
    // Tests can observe event names locally. Never emit IDs, properties or user input.
    if (/^(landing_viewed|upload_opened|photo_(selected|accepted|rejected)|preview_(started|displayed|failed|retry_clicked))$/.test(name)) {
      window.dispatchEvent(new CustomEvent('portrait:funnel', { detail: name }));
    }
  }
}

// Demonstrate the privacy boundary without loading an external SDK.
export function sanitizeNetworkEntry(entry: {
  url: string;
  headers: Record<string, string | null | undefined>;
  body: unknown;
}) {
  return { url: sanitizeUrl(entry.url), headers: sanitizeHeaders(entry.headers), body: '[redacted]' };
}

export function sanitizeHeaders(headers: Record<string, string | null | undefined>): Record<string, string | null | undefined> {
  return Object.fromEntries(Object.entries(headers).map(([key, value]) => [
    key, SAFE_HEADERS.has(key.toLowerCase()) ? value : '[redacted]'
  ]));
}

export function sanitizeUrl(rawUrl: string): string {
  try {
    const url = new URL(rawUrl, window.location.origin);
    if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password) {
      return '/redacted';
    }
    // Paths outside the public application can contain customer asset names.
    const path = url.pathname;
    if (/^\/(?:api\/)?(?:storage|files|uploads|previews\/assets)(?:\/|$)/.test(path)) {
      return '/private-asset';
    }
    if (/^\/(?:api\/)?(?:auth|checkout|orders|order-success|previews|gallery|admin|support|config|styles)(?:\/|$)/.test(path)) {
      const publicSegments = new Set([
        'api', 'auth', 'start', 'verify', 'logout', 'checkout', 'hd', 'print', 'return', 'dev',
        'shipping-rates', 'complete', 'fail', 'expire', 'orders', 'order-success', 'previews',
        'images', 'select', 'share', 'reroll', 'gallery', 'downloads.zip', 'admin', 'metrics',
        'support', 'requests', 'config', 'public', 'styles', 'final', 'share-file', 'retry-checkout', 'resume-render'
      ]);
      return path.split('/').map(part => !part || publicSegments.has(part) ? part : ':id').join('/');
    }
    return ['/', '/privacy', '/terms', '/remake-policy', '/shipping'].includes(path) ? path : '/redacted';
  } catch {
    return '/redacted';
  }
}

export function sanitizeError(error: unknown): string {
  const name = error instanceof Error && ['TypeError', 'RangeError', 'SyntaxError'].includes(error.name)
    ? error.name : 'Error';
  return `${name}: Application error (details redacted)`;
}
