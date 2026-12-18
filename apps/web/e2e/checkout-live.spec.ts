import { expect, test } from '@playwright/test';
import { resolve } from 'node:path';
import {
  expectImagesLoaded, expectUrlReturnsImage, fakeCheckoutOrder, restrictToLocalApp,
  uniqueEmail, uploadDogPhoto, verifyHdDownload
} from './helpers';

test.describe('checkout live flow', () => {
  test.beforeEach(restrictToLocalApp);

  test('checks out the selected preview without pre-checkout OTP and exposes downloadable images', async ({
    page,
    request
  }) => {
    await page.goto('/');
    const photo = resolve(__dirname, '..', '..', '..', 'tests', 'fixtures', 'ai-safety', 'border-terrier.jpg');
    await uploadDogPhoto(page, photo);
    await expectImagesLoaded(page.getByAltText('Selected dog photo preview'), 1);
    await expect(page.locator('.dropzone')).toContainText('Photo ready.');

    await page.getByRole('radio', { name: /Female Feminine accessories/ }).click();
    await page.getByRole('radio', { name: 'Choose Baroque Red style' }).click();
    await expect(page.getByRole('heading', { name: 'Baroque Red' })).toBeVisible();

    const previewRequest = page.waitForRequest(
      req => new URL(req.url()).pathname === '/api/previews' && req.method() === 'POST'
    );
    await page.getByLabel('Portrait workflow').getByRole('button', { name: 'Create my free preview' }).click();
    expect((await previewRequest).postDataJSON()).toMatchObject({
      upload_id: expect.stringMatching(/^upl_/), presentation: 'female', style: 'baroque_red',
      request_id: expect.any(String)
    });
    // Inline generation can outlast the POST deadline and finish through the recovery GET.
    await expectImagesLoaded(page.locator('.preview-card:not(.partial) img'), 3, 540_000);
    await expect(page.getByText('Baroque Red - Female gender - watermarked options')).toBeVisible();
    const previewImageUrls = await page.locator('.preview-card img').evaluateAll((images) =>
      images.map((image) => (image as HTMLImageElement).src)
    );
    for (const imageUrl of previewImageUrls) {
      await expectUrlReturnsImage(request, imageUrl);
    }

    const selection = page.waitForResponse('**/api/previews/images/*/select');
    await page.getByRole('button', { name: 'Select portrait 2' }).click();
    const selected = await selection;
    expect(selected.status()).toBe(200);
    await expect(page.getByRole('button', { name: 'Select portrait 2' })).toHaveAttribute('aria-pressed', 'true');
    const checkoutResponsePromise = page.waitForResponse('**/api/checkout/hd');
    await page.getByRole('button', { name: /^Get HD Digital/ }).click();
    await expect(page.getByRole('heading', { name: 'Unlock HD portrait' })).toHaveCount(0);

    const checkoutResponse = await checkoutResponsePromise;
    expect(checkoutResponse.status()).toBe(200);
    const previewId = checkoutResponse.request().postDataJSON().preview_image_id;
    expect(new URL(selected.url()).pathname).toBe(`/api/previews/images/${previewId}/select`);
    const orderId = await fakeCheckoutOrder(page);
    const checkoutEmail = uniqueEmail();
    await page.getByLabel('Checkout email').fill(checkoutEmail);
    await page.getByRole('button', { name: 'Complete payment' }).click({ timeout: 360_000 });
    await expect(page).toHaveURL(new RegExp(`/order-success/${orderId}`), { timeout: 360_000 });

    const downloadLink = page.getByRole('link', { name: 'Download HD portrait' });
    await expect(downloadLink).toBeVisible({ timeout: 360_000 });
    await verifyHdDownload(page, orderId);
    await page.goBack();
    await page.getByRole('link', { name: 'Open gallery' }).click();
    await expect(page.getByRole('heading', { name: 'Sign in to view your portraits' })).toBeVisible();
    await page.getByLabel('Email', { exact: true }).fill(checkoutEmail);
    await page.getByRole('button', { name: 'Send code', exact: true }).click();
    const codeLabel = page.getByText(/^Development code: \d{6}$/);
    const code = (await codeLabel.innerText()).slice(-6);
    await page.getByLabel('Paste 6-digit code').fill(code);
    await page.getByRole('button', { name: 'Open gallery', exact: true }).click();
    await expect(page.getByRole('heading', { name: 'Account gallery' })).toBeVisible();
    await expectImagesLoaded(page.getByAltText('Purchased unwatermarked dog portrait'), 1);

    // Check the saved order independently using the browser's verified session.
    const galleryResponse = await page.request.get('/api/gallery', { maxRedirects: 0 });
    expect(galleryResponse.status()).toBe(200);
    const galleryPayload = await galleryResponse.json();
    const galleryItem = galleryPayload.find((item: { order: { id: string } }) => item.order.id === orderId);
    expect(galleryItem).toBeTruthy();
    expect(galleryItem.gallery_image_kind).toBe('final_thumbnail');
    expect(galleryItem.order.payment_status).toBe('paid');
    expect(galleryItem.order.render_status).toBe('rendered');
    expect(galleryItem.style_key).toBe('baroque_red');
    expect(new URL(galleryItem.preview_image_url).pathname).toBe(new URL(previewImageUrls[1]).pathname);
    await expectUrlReturnsImage(request, galleryItem.preview_image_url);
    await expectUrlReturnsImage(request, galleryItem.gallery_thumbnail_url);
    await expectUrlReturnsImage(request, galleryItem.order.final_render.image_url);
  });

  test('rejects checkout requests for missing previews without requiring auth', async ({ request }) => {
    const response = await request.post('/api/checkout/hd', {
      data: { preview_image_id: 'pi_missing' },
      maxRedirects: 0
    });
    expect(response.status()).toBe(400);
  });
});
