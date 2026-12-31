import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";

import { api } from "@/lib/api";
import { usePatchUser, useSaveSettings } from "@/lib/queries";

function watchedClient() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const invalidate = vi.spyOn(client, "invalidateQueries");
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return { invalidate, wrapper };
}

describe("useSaveSettings", () => {
  it("refreshes the rows too, so an open editor can't send a stale default-row name back", async () => {
    // The default row's name IS a setting (`row.name_template`). An editor opened from a cached
    // row list after a Settings save would send the old name on Save, and the server writes it
    // back into Settings — undoing the rename.
    vi.spyOn(api, "putSettings").mockResolvedValue({} as never);
    const { invalidate, wrapper } = watchedClient();

    const { result } = renderHook(() => useSaveSettings(), { wrapper });
    await act(() => result.current.mutateAsync({ "row.name_template": "✨ Picks" }));

    const keys = invalidate.mock.calls.map(([filters]) => filters?.queryKey);
    expect(keys).toContainEqual(["settings"]);
    expect(keys).toContainEqual(["collections"]);
  });

  it("refreshes the seasons and the ready-made ones when their language changes", async () => {
    vi.spyOn(api, "putSettings").mockResolvedValue({} as never);
    const { invalidate, wrapper } = watchedClient();

    const { result } = renderHook(() => useSaveSettings(), { wrapper });
    await act(() => result.current.mutateAsync({ "row.language": "da" }));

    const keys = invalidate.mock.calls.map(([filters]) => filters?.queryKey);
    expect(keys).toContainEqual(["seasons"]);
    expect(keys).toContainEqual(["season-presets"]);
  });

  it.each(["row.user_name", "email.user_name"])("reads the people again when %s changes what they are called", async (key) => {
    vi.spyOn(api, "putSettings").mockResolvedValue({} as never);
    const { invalidate, wrapper } = watchedClient();

    const { result } = renderHook(() => useSaveSettings(), { wrapper });
    await act(() => result.current.mutateAsync({ [key]: "username" }));

    expect(invalidate.mock.calls.map(([filters]) => filters?.queryKey)).toContainEqual(["users"]);
  });
});

describe("usePatchUser", () => {
  it.each([
    [{ shown_name: "Sal" }, true],
    [{ nickname: "Sal" }, true],
    [{ enabled: true }, false],
  ])("reads the email previews again only when %o can change a name in them", async (patch, again) => {
    vi.spyOn(api, "patchUser").mockResolvedValue({} as never);
    const { invalidate, wrapper } = watchedClient();

    const { result } = renderHook(() => usePatchUser(), { wrapper });
    await act(() => result.current.mutateAsync({ id: 1, patch }));

    const keys = invalidate.mock.calls.map(([filters]) => filters?.queryKey);
    expect(keys.some((key) => key?.[0] === "email")).toBe(again);
  });
});
