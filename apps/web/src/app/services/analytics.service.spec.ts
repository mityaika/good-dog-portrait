import { AnalyticsService, sanitizeError, sanitizeHeaders, sanitizeNetworkEntry, sanitizeUrl } from './analytics.service';

describe('recording privacy', () => {
  it('exposes only approved event names to the local observer', () => {
    const recorded: unknown[] = [];
    const listen = (event: Event) => recorded.push((event as CustomEvent).detail);
    window.addEventListener('portrait:funnel', listen);
    try {
      const service = new AnalyticsService();
      service.track('unexpected-event');
      service.track('photo_accepted', { attempt_id: 'example' });
      expect(recorded).toEqual(['photo_accepted']);
    } finally {
      window.removeEventListener('portrait:funnel', listen);
    }
  });

  it('redacts bodies, browser URLs, headers, and explicit errors', () => {
    const secret = 'dummy-credential';
    const request = { url: '/api/checkout/return?token=' + secret + '#' + secret,
      headers: { Authorization: secret }, body: secret };
    expect(sanitizeNetworkEntry(request)).toEqual({
      url: '/api/checkout/return', headers: { Authorization: '[redacted]' }, body: '[redacted]'
    });
    expect(sanitizeError(new Error(secret))).not.toContain(secret);
  });

  it('fails closed for malformed, credential-bearing, and asset URLs', () => {
    for (const url of ['http://[dummy-credential', 'https://dummy-credential@example.com',
      'data:text/plain,dummy-credential', '/api/files/dummy-credential?signature=dummy-credential',
      'https://r2.example.com/dummy-credential?X-Amz-Signature=dummy-credential']) {
      expect(sanitizeUrl(url)).not.toContain('dummy-credential');
    }
    expect(sanitizeUrl('/order-success/secret?access_token=secret#secret')).toBe('/order-success/:id');
    expect(sanitizeHeaders({ 'x-api-key': 'secret', cookie: 'secret', 'content-type': 'application/json' }))
      .toEqual({ 'x-api-key': '[redacted]', cookie: '[redacted]', 'content-type': 'application/json' });
    expect(sanitizeError('secret')).not.toContain('secret');
  });
});
