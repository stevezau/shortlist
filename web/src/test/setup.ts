import "@testing-library/jest-dom/vitest";
import { cleanup, configure } from "@testing-library/react";
import { afterEach } from "vitest";

// testing-library gives an async query ONE SECOND to find its element, and that budget is spent on
// whatever else the machine is doing. The dashboard tests render a tree that waits on a query
// (`getReport`) before the assertion's text exists, and under contention that
// exceeded 1s — intermittently, on a different assertion each time, so it read as "the suite is
// flaky" rather than "one timeout is too tight".
//
// Measured 2026-08-25: `vitest run --sequence.shuffle` on two dashboard files failed 2 of 6 runs,
// and 4 of 6 under `--pool=forks` — MORE isolation meaning more failures is the signature of a time
// budget, not of leaked state, because forks are slower to start.
//
// It must stay well UNDER `testTimeout` in vite.config.ts: a test asserting an element never appears
// exhausts this budget, and has to fail its query rather than time the whole test out.
configure({ asyncUtilTimeout: 2500 });

afterEach(() => {
  cleanup();
  // The report query remembers its last response here; one test's report must not be the next one's
  // instant placeholder.
  localStorage.clear();
});

// jsdom has no EventSource, and `useSSE` (lib/sse.ts) is now reachable from more than one page's
// render tree (e.g. `useSyncWatched`, used by the dashboard's Impact report) — a test file that
// never expected to touch SSE would otherwise crash on an unrelated render. A no-op global stub is
// enough for tests that don't care about live events; a test that DOES (run-detail.test.tsx) stubs
// its own richer FakeEventSource, which simply overrides this one for that file.
class NoopEventSource {
  addEventListener(): void {}
  removeEventListener(): void {}
  close(): void {}
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
}
if (typeof globalThis.EventSource === "undefined") {
  // @ts-expect-error minimal stub — jsdom ships no EventSource at all
  globalThis.EventSource = NoopEventSource;
}

// Run animation frames SYNCHRONOUSLY. jsdom schedules `requestAnimationFrame` on a real timer, so a
// callback can still be queued when a test file finishes and vitest tears the jsdom environment
// down — it then runs in a world with no `window` and vitest fails the ENTIRE run with an unhandled
// `ReferenceError: window is not defined`, while reporting every individual test as passed. That is
// a maximally confusing failure: nothing is red except the run.
//
// It bit the v1.2.0 tag build, on a commit whose web suite had already passed three times, so it is
// a genuine race rather than a broken test. A deferred frame buys nothing in jsdom, which has no
// layout to wait for, and running the callback inline removes the window in which it can outlive
// its environment.
globalThis.requestAnimationFrame = (cb: FrameRequestCallback): number => {
  cb(performance.now());
  return 0;
};
globalThis.cancelAnimationFrame = (): void => {};

// Several tests stub these by assigning over the prototype/window (jsdom has neither, so a spy has
// nothing to wrap). Put back what jsdom shipped after every test, so a stub cannot leak into the
// next test in the same worker; vitest's per-file isolation otherwise hides the leak.
//
// jsdom ships no `scrollIntoView`, so "put back what jsdom shipped" used to mean `undefined`. A
// hash-scroll effect still pending when a test ended (settings' `section-layout.tsx`) then ran during
// unmount and threw "scrollIntoView is not a function" — only when CI was slow enough, which made it
// look like a flaky test. `?.` there guards a missing element, not a missing method. A no-op baseline
// keeps the reset callable; tests that assert on scrolling still install their own `vi.fn()`.
if (typeof Element.prototype.scrollIntoView !== "function") {
  Element.prototype.scrollIntoView = function scrollIntoView(): void {};
}
const originalScrollIntoView = Element.prototype.scrollIntoView;
const originalMatchMedia = window.matchMedia;
afterEach(() => {
  Element.prototype.scrollIntoView = originalScrollIntoView;
  window.matchMedia = originalMatchMedia;
});
