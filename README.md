# Good Dog Portrait

Good Dog Portrait turns one dog photo into a set of watermarked previews. The customer can pick a favorite, check out, and download the finished portrait. This local edition lets you follow that journey through an Angular client, a FastAPI backend, and the database.

<p>
  <img src="apps/web/src/assets/first-preview/border-terrier-photo.jpg" alt="Border Terrier source photograph" height="260">
  <img src="apps/web/src/assets/first-preview/border-terrier-preview.jpg" alt="The same dog in a watermarked Renaissance Noble portrait" height="260">
</p>

[Border Terrier by Bill Thompson](https://www.flickr.com/photos/wainwell/14571576883) is licensed under [CC BY 2.0](https://creativecommons.org/licenses/by/2.0/). The resized photo and AI adaptation above are a [prepared example](apps/web/src/assets/first-preview/PROVENANCE.md). The demo uses local image effects so you can exercise the workflow without a model account.

## Try it locally

Use Python 3.12, uv, and Node.js 24 with npm. Start in the repository root. The first install needs access to package registries.

```sh
cd apps/web
npm ci --ignore-scripts --no-audit --no-fund
npm run demo
```

1. Open the loopback address printed in the terminal. The port changes each run.
2. Choose [the sample dog photo](tests/fixtures/ai-safety/border-terrier.jpg), select a style, and create a preview. Try changing styles after generation to see how the UI handles stale results.
3. Select the second preview, choose the HD download, and use `reviewer@example.com` in the simulated checkout. Complete payment and download the result.
4. Press Enter in the terminal to stop. The runner removes its temporary SQLite database, uploads, and generated files on normal exit. Files you download, browser state, and terminal output may remain.

**Use sample data only.** The demo shows a storefront, sample policies, and prices for illustration. Payment, fulfillment, email delivery, and live AI services are disabled. Development sign-in exposes a temporary code locally. Keep the app on loopback. No environment file or provider account is needed.

## A guide to the code

| Question | Where to look |
| --- | --- |
| What if a double tap or a lost response submits the same preview twice? | [Request handling](apps/api/app/api/routes/previews.py), [quota reservations](apps/api/app/services/preview_quota.py), [concurrent requests](tests/test_postgres_reliability.py) |
| How does a partially rendered job reach the screen? | [Studio UI](apps/web/src/app/pages/studio.page.ts), [preview orchestration](apps/api/app/services/preview.py), [visibility tests](apps/web/e2e/first-preview-visibility.spec.ts) |
| What happens if a worker stops halfway through a job? | [Delivery recovery](apps/api/app/services/preview_recovery.py) and [process restart tests](tests/integration/test_preview_worker_restart.py) |
| Which image content is trusted? | [Reference preparation](apps/api/app/services/reference_preparation.py), [artwork verification](apps/api/app/services/artwork_verification.py), [image instruction tests](tests/test_ai_safety.py) |
| How do duplicate payment notifications and expiring links work? | [Webhook receipts](apps/api/app/services/webhook_receipts.py), [billing tests](tests/test_billing_webhooks.py), [signed asset cache](apps/web/src/app/services/signed-asset-cache.ts) |

The [demo runner](scripts/run_release_e2e.py) builds the web client, applies migrations, serves the client and API together, and blocks outbound API socket connections. Jobs run inline. The separate recovery tests run real Celery workers against PostgreSQL and Redis.

## Scope

This is a standalone code sample with new history. It retains integration adapters for review, short example prompts, original style illustrations, synthetic transaction data, and the credited photo. Internal operations, deployment configuration, live model evaluations, model weights, and customer records are excluded. The example adapters accept inline image data only. No analytics SDK or session recorder runs in the browser.

The [test guide](docs/testing.md) covers local checks, browser profiles, and isolated database tests. The API schema is available at `/openapi.json` while the demo is running. The [configuration tests](tests/test_review_defaults.py) demonstrate how inherited credentials are excluded.

Photo attribution and third-party notices remain with the [test image](tests/fixtures/ai-safety/README.md) and [OpenCV reference code](docs/licenses). This sample is provided for evaluation.
