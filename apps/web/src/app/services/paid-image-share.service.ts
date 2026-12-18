import { Injectable } from '@angular/core';
import { PAID_PORTRAIT_SHARE_TITLE, paidPortraitShareText } from '../share-copy';

const FALLBACK_MESSAGE = 'Image sharing is not available in this browser. Use Download, then share from your device.';
const FAILURE_MESSAGE = 'Image sharing failed. Use Download, then share from your device.';

@Injectable({ providedIn: 'root' })
export class PaidImageShareService {
  async share(blob: Blob, orderId: string, format?: string): Promise<string | null> {
    const navigatorWithShare = navigator as Navigator & {
      canShare?: (data: ShareData) => boolean;
      share?: (data: ShareData) => Promise<void>;
    };
    if (!navigatorWithShare.share) {
      return FALLBACK_MESSAGE;
    }

    const file = new File(
      [blob],
      `dog-portrait-${orderId}.${this.extensionFor(format, blob.type)}`,
      { type: blob.type || this.mediaTypeFor(format) }
    );
    const shareData: ShareData = {
      files: [file],
      title: PAID_PORTRAIT_SHARE_TITLE,
      text: paidPortraitShareText()
    };

    if (navigatorWithShare.canShare && !navigatorWithShare.canShare(shareData)) {
      return FALLBACK_MESSAGE;
    }

    try {
      await navigatorWithShare.share(shareData);
      return null;
    } catch (error) {
      if ((error as DOMException)?.name === 'AbortError') {
        return null;
      }
      return FAILURE_MESSAGE;
    }
  }

  private extensionFor(format?: string, mediaType?: string) {
    const normalized = (format || '').toLowerCase();
    if (normalized === 'jpeg') {
      return 'jpg';
    }
    if (['jpg', 'png', 'webp'].includes(normalized)) {
      return normalized;
    }
    if (mediaType === 'image/png') {
      return 'png';
    }
    if (mediaType === 'image/webp') {
      return 'webp';
    }
    return 'jpg';
  }

  private mediaTypeFor(format?: string) {
    const normalized = (format || '').toLowerCase();
    if (normalized === 'png') {
      return 'image/png';
    }
    if (normalized === 'webp') {
      return 'image/webp';
    }
    return 'image/jpeg';
  }
}
