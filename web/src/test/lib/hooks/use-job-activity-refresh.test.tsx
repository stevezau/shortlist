import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useJobActivity } from "@/lib/jobs/job-activity";
import { queryKeys } from "@/lib/queries";
import type { Job } from "@/lib/types";

const { getJobs } = vi.hoisted(() => ({ getJobs: vi.fn() }));

vi.mock("@/lib/api", () => ({ api: { getJobs } }));

const job = (status: Job["status"], kind = "watching_account.transfer") => ({ id: 7, kind, status }) as Job;

function renderActivity(watched: readonly unknown[] = queryKeys.watchSnapshots) {
  const client = new QueryClient();
  client.setQueryData(watched, []);
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  const { result } = renderHook(useJobActivity, { wrapper });
  const stale = () => client.getQueryState(watched)?.isInvalidated;
  return { client, result, stale };
}

describe("useJobActivity and finished jobs", () => {
  beforeEach(() => getJobs.mockReset());

  it("re-reads the undo list once a queued copy has finished", async () => {
    getJobs.mockResolvedValueOnce([job("queued")]).mockResolvedValue([job("done")]);
    const { client, result, stale } = renderActivity();
    await waitFor(() => expect(result.current.data?.[0]?.status).toBe("queued"));
    expect(stale()).toBe(false);

    await client.refetchQueries({ queryKey: queryKeys.jobsActivity });

    await waitFor(() => expect(stale()).toBe(true));
  });

  it.each(["done", "failed"] as const)("re-reads the Requests page once a card rewrite is %s", async (ended) => {
    getJobs
      .mockResolvedValueOnce([job("running", "requests.card_text")])
      .mockResolvedValue([job(ended, "requests.card_text")]);
    const { client, result, stale } = renderActivity(["requests", {}]);
    await waitFor(() => expect(result.current.data?.[0]?.status).toBe("running"));
    expect(stale()).toBe(false);

    await client.refetchQueries({ queryKey: queryKeys.jobsActivity });

    await waitFor(() => expect(stale()).toBe(true));
  });
});
