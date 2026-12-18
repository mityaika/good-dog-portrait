import { test as base } from '@playwright/test';
import { blockExternalRequests } from './helpers';

declare global {
  interface Window {
    sharedPayloads: Array<Record<string, unknown>>;
  }
}

// Baseline public endpoints shared by the provider-mocked browser suite.
// Tests install their scenario routes afterward, so those take precedence.
export const test = base.extend<{ offlineApi: void }>({
  offlineApi: [async ({ context, page }, use) => {
    await blockExternalRequests(context);
    await page.route('**/api/**', async route => {
      const path = new URL(route.request().url()).pathname;
      if (path === '/api/config/public') return route.fulfill({ json: {
        app_name: 'Good Dog Portrait', brand_name: 'Good Dog Portrait', support_email: 'support@example.com',
        hd_price_label: '$9.99', public_site_url: 'http://127.0.0.1:4210', public_api_url: 'http://127.0.0.1:4210/api'
      } });
      if (path === '/api/styles') return route.fulfill({ json: [
        { key: 'renaissance_noble', name: 'Renaissance Noble', description: 'Warm Renaissance portrait.' },
        { key: 'rococo_gold', name: 'Rococo Gold', description: 'Golden Rococo portrait.' }
      ] });
      if (path === '/api/uploads/dog-photo') return route.fulfill({ json: {
        upload_id: 'upl_browser_fixture', validation: { allowed: true, dog_count: 1, human_count: 0, face_visible: true, quality_score: 95, reasons: [] }
      } });
      if (path === '/api/gallery') return route.fulfill({ status: 401, json: { detail: 'Authentication required' } });
      return route.fulfill({ status: 503, json: { detail: 'No mocked response for this endpoint' } });
    });
    await use();
  }, { auto: true }]
});
