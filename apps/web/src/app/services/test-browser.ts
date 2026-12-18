const COOKIE = 'gdp_test_browser';

export function isTestBrowser(): boolean {
  return typeof document !== 'undefined'
    && document.cookie.split(';').some(value => value.trim() === `${COOKIE}=1`);
}

export function isTestBrowserSettings(): boolean {
  return typeof location !== 'undefined' && /^\/test-browser\/?$/.test(location.pathname);
}

export function setTestBrowser(enabled: boolean): boolean {
  const secure = location.protocol === 'https:' ? '; Secure' : '';
  document.cookie = `${COOKIE}=${enabled ? '1' : ''}; Path=/; Max-Age=${enabled ? 31536000 : 0}; SameSite=Lax${secure}`;
  if (isTestBrowser() !== enabled) return false;
  // Notify other open tabs; the cookie remains the sole source of truth.
  try { localStorage.setItem(COOKIE, `${enabled}:${Date.now()}`); } catch { /* Cookie still works. */ }
  return true;
}

export function watchTestBrowserChanges(): void {
  const initial = isTestBrowser();
  const refresh = () => { if (isTestBrowser() !== initial) location.reload(); };
  window.addEventListener('storage', event => { if (event.key === COOKIE) refresh(); });
  window.addEventListener('focus', refresh);
  window.addEventListener('pageshow', refresh);
}
