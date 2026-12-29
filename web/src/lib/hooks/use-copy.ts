import { useEffect, useRef, useState } from "react";

/**
 * Put text on the clipboard. Browsers offer `navigator.clipboard` only over HTTPS or on localhost, and most
 * people open Shortlist at a plain http:// address on their network, so there it copies from a selected box.
 */
async function writeClipboard(text: string): Promise<void> {
  // Missing on plain HTTP, whatever the DOM types say.
  const clipboard = navigator.clipboard as Clipboard | undefined;
  if (clipboard) return clipboard.writeText(text);

  const before = document.activeElement;
  const box = document.createElement("textarea");
  box.value = text;
  box.readOnly = true;
  box.style.cssText = "position:fixed;top:0;left:0;opacity:0";
  // Inside an open dialog, which takes the focus back from anything outside it.
  (before?.closest("[role=dialog], [role=alertdialog]") ?? document.body).append(box);
  try {
    box.focus({ preventScroll: true });
    box.select();
    if (!document.execCommand("copy")) throw new Error("The browser refused to copy.");
  } finally {
    box.remove();
    if (before instanceof HTMLElement) before.focus({ preventScroll: true });
  }
}

type CopyState = "idle" | "copying" | "copied" | "error";

/**
 * One copy-to-clipboard implementation, shared by every "Copy" button in the app.
 *
 * A copy can fail — a denied permission, an unsupported browser — and a failed copy must not throw an unhandled rejection and do nothing visible, so every
 * caller gets an explicit `"error"` state to render.
 *
 * `copy` also accepts a `Promise<string>` so a caller that has to fetch the text first (the
 * diagnostics bundle) can report EITHER failure — the fetch or the clipboard write — through the
 * same `"error"` state, instead of the fetch's own try/catch. That fetch can take longer than the
 * reset, so the state is `"copying"` until it settles and the reset is counted from then. A second
 * `copy` supersedes the first, which then writes nothing.
 */
export function useCopy(resetAfterMs = 2000): {
  state: CopyState;
  copy: (value: string | Promise<string>) => void;
} {
  const [state, setState] = useState<CopyState>("idle");
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const latest = useRef(0);
  const mounted = useRef(true);

  const clearReset = () => {
    if (timer.current !== null) clearTimeout(timer.current);
  };

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      clearReset();
    };
  }, []);

  const copy = (value: string | Promise<string>) => {
    const call = ++latest.current;
    clearReset();
    setState("copying");
    const settle = (result: CopyState) => {
      if (call !== latest.current || !mounted.current) return;
      setState(result);
      timer.current = setTimeout(() => setState("idle"), resetAfterMs);
    };
    void Promise.resolve(value)
      .then((text) => (call === latest.current ? writeClipboard(text) : undefined))
      .then(
        () => settle("copied"),
        () => settle("error"),
      );
  };

  return { state, copy };
}
