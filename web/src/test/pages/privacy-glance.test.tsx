/**
 * The rail's Privacy dot (and the dashboard's Privacy cell) read the live privacy status at a glance.
 *
 * Each read costs a plex.tv roster read AND a PMS collections read. The rail is on every page, so
 * with the page's own options (60s stale, refetch on focus) an owner alt-tabbing anywhere in the app
 * re-read plex.tv every minute. The glance is allowed to be five minutes old and does not chase
 * window focus; the Privacy page itself still reads fresh on open and on "Read again".
 */
import { focusManager, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { usePrivacyGlance } from "@/lib/privacy/privacy-attention";
import { queryKeys, usePrivacyStatus } from "@/lib/queries";

const { getPrivacyStatus } = vi.hoisted(() => ({ getPrivacyStatus: vi.fn() }));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return { ...actual, api: { getPrivacyStatus: () => getPrivacyStatus() } };
});

function mountGlance() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  const { result } = renderHook(() => usePrivacyGlance(), { wrapper });
  return { client, wrapper, result };
}

describe("usePrivacyGlance", () => {
  beforeEach(() => {
    getPrivacyStatus.mockReset();
    getPrivacyStatus.mockResolvedValue({ summary: "clean", accounts: [] });
  });
  afterEach(() => focusManager.setFocused(undefined));

  it("holds a reading for five minutes", async () => {
    const { client, result } = mountGlance();
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    const query = client.getQueryCache().find({ queryKey: queryKeys.privacyStatus });
    expect(query?.observers[0]?.options.staleTime).toBe(5 * 60_000);
  });

  it("does not read plex.tv again on window focus, even once its reading is stale", async () => {
    const { client, result } = mountGlance();
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    // TanStack only refetches on focus when the data is stale, so a fresh reading would prove nothing.
    await act(() => client.invalidateQueries({ queryKey: queryKeys.privacyStatus, refetchType: "none" }));

    // Awaited: the client resumes paused mutations before it tells the queries about the focus.
    await act(async () => {
      focusManager.setFocused(false);
      focusManager.setFocused(true);
    });

    expect(getPrivacyStatus).toHaveBeenCalledTimes(1);
    expect(client.isFetching()).toBe(0);
  });

  it("shares the Privacy page's cache entry, so opening that page shows the same reading", async () => {
    const { wrapper, result } = mountGlance();
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    const page = renderHook(() => usePrivacyStatus(), { wrapper });

    expect(page.result.current.data).toBe(result.current.data);
    expect(getPrivacyStatus).toHaveBeenCalledTimes(1);
  });
});
