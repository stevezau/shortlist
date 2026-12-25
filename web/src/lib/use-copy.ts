import { useEffect, useRef, useState } from "react";

type CopyState = "idle" | "copying" | "copied" | "error";

/**
 * One copy-to-clipboard implementation, shared by every "Copy" button in the app.
 *
 * `navigator.clipboard.writeText` can reject — plain HTTP, a denied permission, an unsupported
 * browser — and a failed copy must not throw an unhandled rejection and do nothing visible, so every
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
      .then((text) => (call === latest.current ? navigator.clipboard.writeText(text) : undefined))
      .then(
        () => settle("copied"),
        () => settle("error"),
      );
  };

  return { state, copy };
}
