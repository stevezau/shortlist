/** The provider the owner has accepted Ask Shortlist's notice for, so a different one asks again. */
const NOTICE_KEY = "shortlist:ask-notice";

export function noticeAccepted(provider: string): boolean {
  try {
    return localStorage.getItem(NOTICE_KEY) === provider;
  } catch {
    return false;
  }
}

export function acceptNotice(provider: string): void {
  try {
    localStorage.setItem(NOTICE_KEY, provider);
  } catch {
    // Without storage the notice comes back next time.
  }
}
