export const PAID_PORTRAIT_SHARE_TITLE = 'My dog portrait';

function shareAppUrl() {
  if (typeof window !== 'undefined' && window.location?.origin) {
    return window.location.origin;
  }
  return '';
}

export function paidPortraitShareText() {
  return `My dog portrait from ${shareAppUrl()}`;
}

export function previewPortraitShareText() {
  return `Try your own dog portrait: ${shareAppUrl()}`;
}
