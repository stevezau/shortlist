/**
 * The `behavior` for a scroll made from script: none for people who asked for reduced motion.
 *
 * Checked in JS because the CSS guard cannot reach a script scroll: `index.css` sets
 * `scroll-behavior: auto !important` under `prefers-reduced-motion`, and a `behavior` option passed to
 * `scrollIntoView` or `scrollTo` overrides the computed value regardless (measured: the scroll
 * animated identically in both modes).
 */
export function scrollBehavior(): ScrollBehavior {
  // Optional call: jsdom has no matchMedia.
  return window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches ? "auto" : "smooth";
}
