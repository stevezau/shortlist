/**
 * A session refetch that fails (the container restarting, a proxy's 502) keeps what is on screen.
 * The session is already known, so swapping the whole page for an error would only throw work away.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";

import { AppRoutes } from "@/App";
import { api, ApiError } from "@/lib/api";
import type * as ApiModule from "@/lib/api";
import { queryKeys } from "@/lib/queries";

// Only the two calls the gates read answer; everything behind them waits, so nothing else is under test.
vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: { ...actual.api, getSession: vi.fn(), getSetupState: vi.fn() },
  };
});

// The page is fetched when it is first shown, which on a busy machine takes longer than a query waits.
beforeAll(() => import("@/pages/setup"));

afterEach(() => vi.unstubAllGlobals());

async function failTheSessionRefetch(path: string, setupCompleted: boolean, landmark: () => Promise<HTMLElement>) {
  vi.stubGlobal("fetch", () => new Promise(() => {}));
  vi.mocked(api.getSession)
    .mockReset()
    .mockResolvedValueOnce({ authenticated: true, login_required: true } as never)
    .mockRejectedValue(new ApiError(502, "Bad gateway."));
  vi.mocked(api.getSetupState).mockResolvedValue({ completed: setupCompleted } as never);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <AppRoutes />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  const shown = await landmark();

  await act(async () => {
    await client.refetchQueries({ queryKey: queryKeys.session });
    // TanStack tells its observers on the next tick; the check below must come after that render.
    await new Promise((resolve) => setTimeout(resolve, 0));
  });

  expect(client.getQueryState(queryKeys.session)?.status).toBe("error");
  expect(shown).toBeInTheDocument();
  expect(screen.queryByText("Bad gateway.")).toBeNull();
}

describe("a failed session refetch", () => {
  it("leaves the app up", async () => {
    await failTheSessionRefetch("/nowhere", true, async () => (await screen.findAllByRole("navigation"))[0]!);
  });

  it("leaves the setup wizard up", async () => {
    await failTheSessionRefetch("/setup", false, () => screen.findByRole("main"));
  });
});
