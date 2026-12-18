import { expect, test } from '@playwright/test';
import { expectImagesLoaded, restrictToLocalApp, uploadDogPhoto } from './helpers';

test.describe('studio live preview flow', () => {
  test.beforeEach(restrictToLocalApp);

  test('uploads, configures, explicitly renders, and marks changed previews stale', async ({ page }) => {
    const previewRequests: string[] = [];

    page.on('request', (request) => {
      if (request.url().includes('/api/previews') && request.method() === 'POST') {
        previewRequests.push(request.postData() ?? '{}');
      }
    });

    await page.goto('/');
    await expect(page.getByRole('heading', { name: 'Turn your dog into wall art.' })).toBeVisible();
    await expect(page.getByText('No generated previews yet.')).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Choose dog photo', exact: true })).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Renaissance Noble' })).toBeVisible();
    await expect(page.getByRole('radiogroup', { name: 'Portrait style' }).getByRole('radio')).toHaveCount(8);
    await expect(page.locator('.render-button')).toBeDisabled();

    await uploadDogPhoto(page);
    await expect(page.getByRole('img', { name: 'Selected dog photo preview' })).toBeVisible();
    await expect(page.locator('.dropzone strong')).toHaveText('dog-upload.jpg');
    await expect(page.locator('.upload-copy')).toContainText('Photo ready.');
    await expect(page.locator('.render-button')).toBeEnabled();
    await expect(page.getByText('No generated previews yet.')).toHaveCount(0);
    await page.waitForTimeout(1000);
    expect(previewRequests).toHaveLength(0);

    await page.getByRole('radio', { name: /Female Feminine accessories/ }).click();
    await page.getByRole('button', { name: 'Next style' }).click();
    await expect(page.getByRole('heading', { name: 'Naval Commander' })).toBeVisible();
    const navalSample = page.getByRole('img', { name: /German Shepherd in a gold-trimmed navy mantle/ });
    await expectImagesLoaded(navalSample, 1);
    await expect(navalSample).toHaveAttribute('src', 'assets/style-previews/naval-commander.png?v=mantle');
    const navalSize = (await navalSample.boundingBox())!;
    expect(Math.abs(navalSize.width * 4 / 3 - navalSize.height)).toBeLessThan(1);
    await expect(page.locator('.style-card-copy')).toContainText('navy mantle');
    await page.getByRole('radio', { name: 'Choose Florentine Ivory style' }).click();
    await expect(page.getByRole('heading', { name: 'Florentine Ivory' })).toBeVisible();
    await expectImagesLoaded(page.getByRole('img', { name: 'Florentine Ivory Labrador Retriever sample dog portrait preview' }), 1);
    await page.getByRole('radio', { name: 'Choose Rococo Azure style' }).click();
    await expect(page.getByRole('heading', { name: 'Rococo Azure' })).toBeVisible();
    await expectImagesLoaded(page.getByRole('img', { name: 'Rococo Azure Poodle sample dog portrait preview' }), 1);
    await expect(page.locator('.render-summary-line')).toContainText('Female');
    await expect(page.locator('.render-summary-line')).toContainText('Rococo Azure');
    await expect(page.locator('.render-summary-line')).toContainText('dog-upload.jpg');
    await page.waitForTimeout(1000);
    expect(previewRequests).toHaveLength(0);

    await page.getByLabel('Portrait workflow').getByRole('button', { name: 'Create my free preview' }).click();
    await expect(page.locator('.render-button')).toBeDisabled();
    await expect(page.getByRole('heading', { name: /Sending your preview request|Creating your preview/ })).toBeVisible();
    await expect(page.locator('.generation-state')).toContainText('Your preview will appear here when it is ready.');
    await expect.poll(async () => {
      const rect = await page.locator('.generation-state').evaluate((element) => {
        const box = element.getBoundingClientRect();
        return { top: box.top, bottom: box.bottom, height: window.innerHeight };
      });
      return rect.top >= 0 && rect.bottom <= rect.height;
    }).toBe(true);
    await expect(page.locator('.mobile-action-bar')).toBeHidden();
    await expect.poll(() => previewRequests.length).toBe(1);
    expect(JSON.parse(previewRequests[0])).toMatchObject({
      style: 'rococo_azure',
      presentation: 'female',
      request_id: expect.any(String)
    });
    await expectImagesLoaded(page.locator('.preview-card:not(.partial) img'), 3, 540_000);
    await expect(page.getByText('Rococo Azure - Female gender - watermarked options')).toBeVisible();

    await page.getByRole('button', { name: 'Previous style' }).click();
    await expect(page.getByText('Your choices changed. Create updated previews before choosing one.')).toBeVisible();
    await expect(page.getByRole('button', { name: /^Get HD Digital/ })).toBeDisabled();
    await expect(page.getByRole('button', { name: 'Create updated previews' }).first()).toBeVisible();
    await page.waitForTimeout(1000);
    expect(previewRequests).toHaveLength(1);

    await page.setViewportSize({ width: 768, height: 1024 });
    await expect(page.getByRole('radiogroup', { name: 'Dog gender' })).toBeVisible();
    await expect(page.getByRole('radio', { name: /Neutral No gendered clothing cues/ })).toBeVisible();
    const genderOptionMetrics = await page.locator('.segment-option').evaluateAll((options) =>
      options.map((option) => {
        const rect = option.getBoundingClientRect();
        return { left: rect.left, top: rect.top, width: rect.width, height: rect.height };
      })
    );
    expect(new Set(genderOptionMetrics.map((metric) => Math.round(metric.top))).size).toBe(1);
    expect(new Set(genderOptionMetrics.map((metric) => Math.round(metric.height))).size).toBe(1);
    await expect(page.getByRole('button', { name: 'Create updated previews' }).first()).toBeVisible();
  });

  test('shows account menu without customer metrics navigation', async ({ page }) => {
    await page.goto('/');
    await expect(page.getByRole('link', { name: 'Studio', exact: true })).toBeVisible();
    await expect(page.getByRole('link', { name: 'Metrics', exact: true })).toHaveCount(0);
    await expect(page.getByRole('link', { name: 'Gallery', exact: true })).toHaveCount(0);

    await page.getByRole('button', { name: 'Account menu' }).click();
    await page.getByRole('link', { name: 'My Gallery' }).click();
    await expect(page.getByRole('heading', { name: 'Account gallery' })).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Sign in to view your portraits' })).toBeVisible();
    await expect(page.getByLabel('Email')).toBeVisible();
    await page.getByRole('button', { name: 'Account menu' }).click();
    await expect(page.getByRole('banner').getByRole('button', { name: 'Support', exact: true })).toBeVisible();
  });
});
