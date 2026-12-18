import { PreviewFunnelService } from './preview-funnel.service';
import { AnalyticsService } from './analytics.service';

describe('first preview funnel', () => {
  beforeEach(() => sessionStorage.clear());

  it('deduplicates jobs across rerenders and page reloads without dropping different jobs', () => {
    const analytics = jasmine.createSpyObj<AnalyticsService>('analytics', ['track']);
    const funnel = new PreviewFunnelService(analytics);
    funnel.track('preview_started', { job_id: 'ps_1' }, 'ps_1');
    funnel.track('preview_started', { job_id: 'ps_1' }, 'ps_1');
    funnel.track('preview_displayed', { job_id: 'ps_1' }, 'ps_1');
    new PreviewFunnelService(analytics).track('preview_displayed', { job_id: 'ps_1' }, 'ps_1');
    funnel.track('preview_displayed', { job_id: 'ps_2' }, 'ps_2');
    expect(analytics.track.calls.allArgs().map(args => args[0]))
      .toEqual(['preview_started', 'preview_displayed', 'preview_displayed']);
  });

  it('ignores transport and storage failures', () => {
    const analytics = jasmine.createSpyObj<AnalyticsService>('analytics', ['track']);
    analytics.track.and.throwError('blocked');
    spyOn(Storage.prototype, 'setItem').and.throwError('blocked');
    const funnel = new PreviewFunnelService(analytics);
    expect(() => funnel.track('landing_viewed', {}, 'studio')).not.toThrow();
  });
});
