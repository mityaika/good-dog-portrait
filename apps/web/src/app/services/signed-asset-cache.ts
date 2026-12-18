export function assetKey(url: string): string {
  try { const parsed = new URL(url, window.location.origin); return parsed.origin + parsed.pathname; }
  catch { return url; }
}

export function assetExpiry(url: string): number | null {
  try {
    const params = new URL(url, window.location.origin).searchParams;
    const local = params.get('expires');
    if (local && /^\d+$/.test(local)) return Number(local) * 1000;
    const date = params.get('X-Amz-Date');
    const seconds = params.get('X-Amz-Expires');
    if (date && /^\d{8}T\d{6}Z$/.test(date) && seconds && /^\d+$/.test(seconds)) {
      const iso = `${date.slice(0, 4)}-${date.slice(4, 6)}-${date.slice(6, 8)}T${date.slice(9, 11)}:${date.slice(11, 13)}:${date.slice(13, 15)}Z`;
      const expiry = Date.parse(iso) + Number(seconds) * 1000;
      return Number.isFinite(expiry) ? expiry : null;
    }
  } catch { /* Unknown/malformed URLs must never keep a stale cached value. */ }
  return null;
}

export function assetValidBeyondMargin(url: string, now = Date.now()): boolean {
  const expires = assetExpiry(url);
  return expires !== null && Number.isFinite(expires) && expires > now + 60_000;
}

export class SignedAssetCache {
  private readonly urls = new Map<string, string>();
  private readonly refreshed = new Set<string>();

  resolve(latest: string, now = Date.now()): string {
    const key = assetKey(latest);
    const cached = this.urls.get(key);
    if (cached && assetExpiry(latest) !== null && assetValidBeyondMargin(cached, now)) return cached;
    this.urls.set(key, latest);
    return latest;
  }

  refreshOnce(url: string): boolean {
    const key = assetKey(url);
    if (this.refreshed.has(key)) return false;
    this.refreshed.add(key);
    this.urls.delete(key);
    return true;
  }
}
