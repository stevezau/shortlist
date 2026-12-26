/**
 * What the dev server forwards to the backend: every path `src/lib/api.ts` calls.
 *
 * Not all of `/assistant`: `/assistant/consent` and `/assistant/changes/:id` are pages of the app.
 */
export function devProxy(target: string) {
  const backend = { target, changeOrigin: true };
  return { "/api": backend, "/assistant/grants": backend, "/assistant/oauth": backend };
}
