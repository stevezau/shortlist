import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useJobActivity } from "@/lib/jobs/job-activity";
import { queryKeys } from "@/lib/queries";
import type { Job } from "@/lib/types";

const { getJobs } = vi.hoisted(() => ({ getJobs: vi.fn() }));

vi.mock("@/lib/api", () => ({ api: { getJobs } }));

const job = (status: Job["status"]) => ({ id: 7, kind: "watching_account.transfer", status }) as Job;

function renderActivity() {
  const client = new QueryClient();
  client.setQueryData(queryKeys.watchSnapshots, []);
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  const { result } = renderHook(useJobActivity, { wrapper });
  const stale = () => client.getQueryState(queryKeys.watchSnapshots)?.isInvalidated;
  return { client, result, stale };
}

describe("useJobActivity and watch-history copies", () => {
  beforeEach(() => getJobs.mockReset());

  it("re-reads the undo list once a queued copy has finished", async () => {
    getJobs.mockResolvedValueOnce([job("queued")]).mockResolvedValue([job("done")]);
    const { client, result, stale } = renderActivity();
    await waitFor(() => expect(result.current.data?.[0]?.status).toBe("queued"));
    expect(stale()).toBe(false);

    await client.refetchQueries({ queryKey: queryKeys.jobsActivity });

    await waitFor(() => expect(stale()).toBe(true));
  });
});
