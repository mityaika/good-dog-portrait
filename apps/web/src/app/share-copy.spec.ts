import { paidPortraitShareText, previewPortraitShareText } from './share-copy';

describe('share copy', () => {
  it('includes the current app origin in paid portrait share text', () => {
    expect(paidPortraitShareText()).toBe(`My dog portrait from ${window.location.origin}`);
  });

  it('includes the current app origin in preview share text', () => {
    expect(previewPortraitShareText()).toBe(`Try your own dog portrait: ${window.location.origin}`);
  });
});
