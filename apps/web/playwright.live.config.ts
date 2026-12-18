import { defineConfig, devices } from '@playwright/test';

const browserChannel = process.env['E2E_BROWSER_CHANNEL'];

const baseURL = new URL(process.env['E2E_BASE_URL'] ?? 'http://127.0.0.1:4210');
if (baseURL.protocol !== 'http:' || !['127.0.0.1', 'localhost', '[::1]'].includes(baseURL.hostname)
  || baseURL.username || baseURL.password) {
  throw new Error('Browser tests require a local HTTP origin.');
}

// The release runner starts a temporary local API and serves the Angular build.
export const browserDefaults = defineConfig({
  testDir: './e2e',
  forbidOnly: !!process.env['CI'],
  reporter: [['list'], ['html', { open: 'never' }]],
  use: {
    baseURL: baseURL.origin,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    serviceWorkers: 'block'
  },
  projects: [{
    name: 'mobile-chromium',
    use: { ...devices['Pixel 7'], ...(browserChannel ? { channel: browserChannel } : {}) }
  }]
});

export default defineConfig({
  ...browserDefaults,
  testMatch: ['checkout-live.spec.ts', 'studio-live.spec.ts'],
  timeout: 90_000,
  expect: { timeout: 20_000 },
  workers: 1
});
