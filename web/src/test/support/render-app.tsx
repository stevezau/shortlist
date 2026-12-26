import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter, Route, Routes } from "react-router";

/** A query client for one test: a failing query fails at once instead of retrying past the assertion. */
export function testClient(): QueryClient {
  return new QueryClient({ defaultOptions: { queries: { retry: false } } });
}

/**
 * Render under the providers the app wraps every page in. `at` is the address to open; `path` is the
 * route pattern, for a component that reads URL parameters. Pass `client` to seed or inspect the cache.
 */
export function renderWithProviders(
  ui: ReactNode,
  { at = "/", path, client = testClient() }: { at?: string; path?: string; client?: QueryClient } = {},
) {
  const view = render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[at]}>
        {path ? (
          <Routes>
            <Route path={path} element={ui} />
          </Routes>
        ) : (
          ui
        )}
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { ...view, client };
}
