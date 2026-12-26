import { QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";

import { SEND_BATCH } from "@/lib/requests/request-batches";
import { useBatchedSend } from "@/lib/hooks/use-batched-send";
import { testClient } from "@/test/support/render-app";

const sendRequests = vi.fn();

vi.mock("@/lib/api", () => ({
  api: { sendRequests: (ids: number[]) => sendRequests(ids) },
}));

function wrapper({ children }: { children: ReactNode }) {
  const client = testClient();
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

describe("useBatchedSend", () => {
  it("sends no further batch once the page is left", async () => {
    sendRequests.mockReset();
    let finishFirst: (value: unknown) => void = () => {};
    sendRequests.mockImplementationOnce(
      () => new Promise((resolve) => (finishFirst = resolve)),
    );
    sendRequests.mockResolvedValue({ sent: SEND_BATCH });
    const ids = Array.from({ length: SEND_BATCH * 3 }, (_, i) => i + 1);

    const { result, unmount } = renderHook(() => useBatchedSend(), { wrapper });
    act(() => {
      void result.current.start(ids);
    });
    await waitFor(() => expect(sendRequests).toHaveBeenCalledTimes(1));

    unmount();
    await act(async () => {
      finishFirst({ sent: SEND_BATCH });
      await Promise.resolve();
    });

    expect(sendRequests).toHaveBeenCalledTimes(1);
  });

  it("collects a line for each skipped title and ignores other outcomes", async () => {
    sendRequests.mockReset();
    sendRequests.mockResolvedValue({
      sent: 1,
      outcomes: [
        { id: 1, title: "Held", status: "skipped_claimed", detail: "A send of this title is still running." },
        { id: 2, title: "Fine", status: "requested", detail: "" },
      ],
    });
    const { result } = renderHook(() => useBatchedSend(), { wrapper });
    await act(async () => {
      await result.current.start([1, 2]);
    });
    expect(result.current.progress?.skipped).toEqual([
      "Skipped Held: A send of this title is still running.",
    ]);
  });
});
