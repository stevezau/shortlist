import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";

import { queryKeys, useSaveSettings, useSetUserRowOverride } from "@/lib/queries";

vi.mock("@/lib/api", () => ({
  api: {
    putSettings: (values: object) => Promise.resolve(values),
    setUserRowOverride: () => Promise.resolve({}),
  },
}));

function setup<T>(hook: () => T, keys: readonly (readonly unknown[])[]) {
  const client = new QueryClient();
  keys.forEach((key) => client.setQueryData(key, "read before the save"));
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  const stale = () => keys.map((key) => client.getQueryState(key)?.isInvalidated);
  return { ...renderHook(hook, { wrapper }), stale };
}

const APPS = [queryKeys.arrOptions("radarr"), queryKeys.seerrOptions, queryKeys.requestRowSources("", null)];
const AI = [queryKeys.themeCapabilities, queryKeys.imageProvider, queryKeys.plans, queryKeys.agentStatus];

describe("useSaveSettings", () => {
  async function saveThenStale(values: Record<string, unknown>) {
    const { result, stale } = setup(useSaveSettings, [...APPS, ...AI]);
    await act(() => result.current.mutateAsync(values));
    return stale();
  }

  it.each(["requests.radarr.url", "requests.sonarr.url", "requests.overseerr.apikey"])(
    "re-reads what came through Radarr, Sonarr and Overseerr when %s is saved",
    async (key) => {
      expect(await saveThenStale({ [key]: "changed" })).toEqual([true, true, true, false, false, false, false]);
    },
  );

  it("re-reads what the AI provider can do when the provider is saved", async () => {
    expect(await saveThenStale({ "curator.provider": "openai_compatible" })).toEqual([false, false, false, true, true, true, true]);
  });

  it("leaves those reads alone for an ordinary setting", async () => {
    expect(await saveThenStale({ "requests.min_votes": 10 })).toEqual([false, false, false, false, false, false, false]);
  });
});

describe("useSetUserRowOverride", () => {
  it("re-reads the person's rows and history mixes, however the save was sent", async () => {
    const { result, stale } = setup(
      () => useSetUserRowOverride(4),
      [queryKeys.userRows(4), queryKeys.userHistoryMix(4, 2)],
    );

    result.current.mutate({ collectionId: 2, patch: { row_size: 10 } });

    await waitFor(() => expect(stale()).toEqual([true, true]));
  });
});
