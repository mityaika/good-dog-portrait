import { assetExpiry, assetValidBeyondMargin, SignedAssetCache } from './signed-asset-cache';

describe('signed image URL cache', () => {
  const now = Date.parse('2026-09-24T12:00:00Z');
  const local = (seconds: number) => `/api/files/test.jpg?expires=${now / 1000 + seconds}&signature=dummy`;
  const r2 = (seconds: number) => `https://r2.example/test.jpg?X-Amz-Date=20260924T120000Z&X-Amz-Expires=${seconds}&X-Amz-Signature=dummy`;

  it('keeps valid local and R2 links stable and replaces expiring links', () => {
    for (const url of [local, r2]) {
      const cache = new SignedAssetCache();
      expect(cache.resolve(url(300), now)).toBe(url(300));
      expect(cache.resolve(url(600), now)).toBe(url(300));
      expect(cache.resolve(url(900), now + 240_000)).toBe(url(900));
      expect(cache.resolve(url(1200), now + 901_000)).toBe(url(1200));
    }
  });
  it('uses the latest URL if expiry is unknown and refreshes failed assets only once', () => {
    const cache = new SignedAssetCache();
    expect(cache.resolve('/image?token=old', now)).toBe('/image?token=old');
    expect(cache.resolve('/image?token=new', now)).toBe('/image?token=new');
    cache.resolve(local(300), now);
    expect(cache.refreshOnce(local(300))).toBeTrue();
    expect(cache.resolve(local(600), now)).toBe(local(600));
    expect(cache.refreshOnce(local(600))).toBeFalse();
    expect(assetExpiry('http://[')).toBeNull();
    expect(assetValidBeyondMargin(local(60), now)).toBeFalse();
  });
});
