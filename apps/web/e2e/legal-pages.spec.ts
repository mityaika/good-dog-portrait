import { expect, Page } from '@playwright/test';
import { test } from './mock-api.fixture';

async function routeSharedApi(page: Page) {
  await page.route('**/api/config/public', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ support_email: 'support@example.com', hd_price_label: '$9.99', app_name: 'Good Dog Portrait', brand_name: 'Good Dog Portrait', public_site_url: 'http://127.0.0.1:4210', public_api_url: 'http://127.0.0.1:4210/api' })
    });
  });
  await page.route('**/api/styles', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify([
        {
          key: 'renaissance_noble',
          name: 'Renaissance Noble',
          description: 'Old-master wardrobe, warm gallery lighting, and noble portrait mood.'
        }
      ])
    });
  });
}

async function expectFooter(page: Page) {
  const footer = page.locator('.site-footer');
  await expect(footer).toBeVisible();
  await expect(footer.getByRole('link', { name: 'Privacy' })).toBeVisible();
  await expect(footer.getByRole('link', { name: 'Terms' })).toBeVisible();
  await expect(footer.getByRole('link', { name: 'Remake Policy' })).toBeVisible();
  await expect(footer.getByRole('link', { name: /Refund/i })).toHaveCount(0);
  const supportButton = footer.getByRole('button', { name: 'Support' });
  await expect(supportButton).toBeVisible();
  await supportButton.click();
  const supportDialog = page.getByRole('dialog', { name: 'How can we help?' });
  await expect(supportDialog).toBeVisible();
  await expect(supportDialog.getByText('not refundable once production begins, except where required by law')).toBeVisible();
  await expect(supportDialog.getByText('corrected remake or other required remedy')).toBeVisible();
  await page.getByRole('button', { name: 'Close support' }).click();
}

test.describe('legal pages', () => {
  test.beforeEach(async ({ page }) => {
    await routeSharedApi(page);
  });

  test('shows footer links on customer pages', async ({ page }) => {
    await page.goto('/');
    await expect(page.getByRole('heading', { name: 'Turn your dog into wall art.' })).toBeVisible();
    await expectFooter(page);

    await page.route('**/api/gallery', async (route) => {
      await route.fulfill({
        status: 401,
        contentType: 'application/json',
        body: JSON.stringify({ detail: 'Authentication required' })
      });
    });
    await page.goto('/gallery');
    await expect(page.getByRole('heading', { name: 'Sign in to view your portraits' })).toBeVisible();
    await expectFooter(page);

    await page.route('**/api/orders/ord_legal_footer', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          id: 'ord_legal_footer',
          product_type: 'digital',
          payment_status: 'pending',
          render_status: 'not_started',
          checkout_url: '',
          created_at: '2026-04-28T00:00:00Z',
          final_render: null
        })
      });
    });
    await page.goto('/order-success/ord_legal_footer');
    await expect(page.getByRole('heading', { name: 'Confirming your payment.' })).toBeVisible();
    await expectFooter(page);
  });

  test('renders legal policy pages with required copy', async ({ page }) => {
    await page.goto('/privacy');
    await expect(page.getByRole('heading', { name: 'Privacy Policy' })).toBeVisible();
    await expect(page.getByText('Uploaded dog photos')).toBeVisible();
    await expect(page.getByText('OpenAI')).toBeVisible();
    await expect(page.getByText('Stripe checkout identifiers')).toBeVisible();
    await expect(page.getByText('Shared preview links are public-by-link')).toBeVisible();
    await expect(page.getByText('request access, correction, deletion, or export')).toBeVisible();

    await page.goto('/terms');
    await expect(page.getByRole('heading', { name: 'Terms of Use' })).toBeVisible();
    await expect(page.getByText('one dog per upload')).toBeVisible();
    await expect(page.getByText('Free previews are low-resolution and watermarked')).toBeVisible();
    await expect(page.getByText('personal, non-commercial use')).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Custom Portrait Remakes' })).toBeVisible();
    await expect(page.getByText('not refundable once production begins, except where required by law')).toBeVisible();
    await expect(page.getByText('corrected remake or other required remedy')).toBeVisible();
    await expect(page.getByText('Remakes are not unlimited')).toBeVisible();

    await page.goto('/remake-policy');
    await expect(page.getByRole('heading', { name: 'Custom Portrait & Remake Policy' })).toBeVisible();
    await expect(page.getByText('not refundable once production begins, except where required by law')).toBeVisible();
    await expect(page.getByText('wrong item')).toBeVisible();
    await expect(page.getByText('failed to deliver the purchased product')).toBeVisible();
    await expect(page.getByText('corrected remake, replacement, store credit, or another legally required remedy')).toBeVisible();
    await expect(page.getByText('Change of mind after purchase')).toBeVisible();
    await expect(page.getByText(/money back/i)).toHaveCount(0);
    await expect(page.getByText(/guarantee/i)).toHaveCount(0);
    await expect(page.getByRole('link', { name: /Refund Policy/i })).toHaveCount(0);
  });

  test('opens the support assistant and sends an escalated request', async ({ page }) => {
    const supportRequests: Array<Record<string, unknown>> = [];
    await page.route('**/api/support/requests', async (route) => {
      supportRequests.push(route.request().postDataJSON() as Record<string, unknown>);
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ status: 'sent' })
      });
    });

    await page.goto('/privacy');
    await page.locator('.site-footer').getByRole('button', { name: 'Support' }).click();
    await page.getByLabel('Topic').selectOption('checkout_payment');
    await expect(page.getByText('Stripe handles checkout.')).toBeVisible();
    await page.getByRole('button', { name: 'Send a request' }).click();
    await page.getByLabel('Email').fill('buyer@example.com');
    await page.getByLabel('Order ID or link').fill('ord_support_e2e');
    await page.getByLabel('Message').fill('Payment finished but the portrait still looks pending.');
    await page.getByRole('button', { name: 'Send request' }).click();

    await expect(page.getByRole('heading', { name: 'Thank you' })).toBeVisible();
    await expect(page.getByText('Thank you. We will reply by email.')).toBeVisible();
    await page.getByRole('button', { name: 'Close', exact: true }).click();
    await expect(page.getByRole('dialog', { name: 'Thank you' })).toBeHidden();
    expect(supportRequests).toHaveLength(1);
    expect(supportRequests[0]).toMatchObject({
      email: 'buyer@example.com',
      topic: 'checkout_payment',
      message: 'Payment finished but the portrait still looks pending.',
      order_id: 'ord_support_e2e'
    });
    expect(String(supportRequests[0]['page_url'])).toContain('/privacy');
  });

  test('keeps footer usable on mobile and redirects unknown routes to studio', async ({ page }) => {
    await page.goto('/privacy');
    const footerBox = await page.locator('.site-footer').boundingBox();
    const viewport = page.viewportSize();
    expect(footerBox?.width).toBeLessThanOrEqual(viewport?.width ?? 10000);
    await expectFooter(page);

    await page.goto('/not-a-real-page');
    await expect(page).toHaveURL(/\/$/);
    await expect(page.getByRole('heading', { name: 'Turn your dog into wall art.' })).toBeVisible();
  });
});
