import { defineConfig, devices, type Project } from '@playwright/test';
import { browserDefaults } from './playwright.live.config';

// Keep the full regression suite on the original project. Other browsers exercise
// the customer journey at their own viewport, without repeating fixed-size cases.
const journeys = [
  'upload-validation.spec.ts', 'first-preview-journey.spec.ts', 'first-preview-visibility.spec.ts', 'preview-partial-failure.spec.ts',
  'checkout-return.spec.ts', 'promo-checkout.spec.ts', 'gallery.spec.ts'
];
const pixel = devices['Pixel 7'];
const profiles: Project[] = [
  { name: 'desktop-chrome', use: {
    browserName: 'chromium', channel: 'chrome', viewport: { width: 1920, height: 1080 }
  } },
  { name: 'laptop-chromium', use: {
    ...devices['Desktop Chrome'], viewport: { width: 1366, height: 768 }
  } },
  { name: 'desktop-firefox', use: { ...devices['Desktop Firefox'] } },
  { name: 'desktop-webkit', use: { ...devices['Desktop Safari'] } },
  { name: 'iphone-15-pro-max', use: { ...devices['iPhone 15 Pro Max'] } },
  // Approximate CSS sizes with room for browser controls. These models have
  // no built-in Playwright profile and still need physical device checks.
  { name: 'iphone-17-pro', use: {
    ...devices['iPhone 15 Pro'], screen: { width: 402, height: 874 }, viewport: { width: 402, height: 714 }
  } },
  { name: 'pixel-10-pro', use: {
    ...pixel, userAgent: pixel.userAgent.replace('Android 14; Pixel 7', 'Android 16; Pixel 10 Pro'),
    screen: { width: 410, height: 914 }, viewport: { width: 410, height: 838 }, deviceScaleFactor: 3.125
  } },
  { name: 'galaxy-s24', use: { ...devices['Galaxy S24'] } },
  { name: 'ipad-pro', use: { ...devices['iPad Pro 11'] } }
];

export default defineConfig({
  ...browserDefaults,
  workers: 3,
  use: { ...browserDefaults.use, contextOptions: { reducedMotion: 'reduce' } },
  projects: [
    ...browserDefaults.projects!,
    ...profiles.map(profile => ({ ...profile, testMatch: journeys, grepInvert: /@fixed-viewport/ }))
  ],
  testMatch: [
    ...journeys, 'preview-error.spec.ts', 'preview-share.spec.ts',
    'order-success.spec.ts', 'legal-pages.spec.ts',
    'printful-checkout-regression.spec.ts', 'audit-regressions.spec.ts',
    'photo-cleanup.spec.ts',
    'preview-wake-lock.spec.ts', 'preview-deployment-recovery.spec.ts', 'test-browser.spec.ts'
  ],
  timeout: 60_000,
  expect: { timeout: 10_000 },
  webServer: process.env['E2E_MANAGE_SERVERS'] === '0' ? undefined : {
    command: 'node node_modules/@angular/cli/bin/ng.js serve --host=127.0.0.1 --port=4210',
    url: 'http://127.0.0.1:4210', reuseExistingServer: false, timeout: 120_000
  }
});
