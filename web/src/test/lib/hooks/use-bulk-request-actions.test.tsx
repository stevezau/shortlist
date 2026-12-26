import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";

import { queryKeys, useRejectRequests } from "@/lib/queries";
import { ACTION_CHUNK } from "@/lib/requests/request-batches";

const { rejectRequests } = vi.hoisted(() => ({ rejectRequests: vi.fn() }));

vi.mock("@/lib/api", () => ({ api: { rejectRequests } }));

describe("a bulk inbox action that fails part-way", () => {
  it("still re-reads the list, because the first chunk has applied", async () => {
    rejectRequests.mockResolvedValueOnce({ rejected: ACTION_CHUNK }).mockRejectedValueOnce(new Error("busy"));
    const client = new QueryClient();
    client.setQueryData(queryKeys.requests, []);
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );
    const { result } = renderHook(useRejectRequests, { wrapper });
    const ids = Array.from({ length: ACTION_CHUNK + 1 }, (_, i) => i + 1);

    await act(async () => {
      await expect(result.current.mutateAsync(ids)).rejects.toThrow("busy");
    });

    expect(rejectRequests).toHaveBeenCalledTimes(2);
    expect(client.getQueryState(queryKeys.requests)?.isInvalidated).toBe(true);
  });
});
