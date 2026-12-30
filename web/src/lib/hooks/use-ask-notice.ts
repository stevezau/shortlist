import { useState } from "react";

const NOTICE_KEY = "shortlist:ask-notice";

function savedProvider(): string | null {
  try {
    return localStorage.getItem(NOTICE_KEY);
  } catch {
    return null;
  }
}

/**
 * Whether the owner has accepted what Ask Shortlist sends to this provider. A different one asks again. The only
 * place that decides it: nothing may be sent until it is accepted.
 */
export function useAskNotice(provider: string | undefined) {
  const [saved, setSaved] = useState(savedProvider);
  return {
    accepted: provider !== undefined && saved === provider,
    accept: () => {
      if (provider === undefined) return;
      try {
        localStorage.setItem(NOTICE_KEY, provider);
      } catch {
        // Without storage the notice comes back next time.
      }
      setSaved(provider);
    },
  };
}

export type AskNotice = ReturnType<typeof useAskNotice>;
