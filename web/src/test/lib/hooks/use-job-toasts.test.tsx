import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { Job } from "@/lib/types";
import { useJobToasts } from "@/lib/hooks/use-job-toasts";

const {
  getJobs,
  getJobCatalog,
  toastStarted,
  toastSuccess,
  toastError,
  toastDismiss,
} = vi.hoisted(() => ({
  getJobs: vi.fn(),
  getJobCatalog: vi.fn(),
  toastStarted: vi.fn(),
  toastSuccess: vi.fn(),
  toastError: vi.fn(),
  toastDismiss: vi.fn(),
}));

vi.mock("sonner", () => ({
  toast: Object.assign(toastStarted, { success: toastSuccess, error: toastError, dismiss: toastDismiss }),
}));

vi.mock("@/lib/api", () => ({
  api: {
    getJobs: (
      kind?: string,
      limit?: number,
      status?: string,
      excludeRoutine?: boolean,
    ) => getJobs(kind, limit, status, excludeRoutine),
    getJobCatalog: () => getJobCatalog(),
  },
}));

function job(patch: Partial<Job> & { id: number }): Job {
  return {
    // NOT a per-user kind: those are deliberately silent on success (the page announces them), so
    // using one here would make these tests about the suppression rather than the mechanism.
    kind: "backup.take",
    status: "done",
    attempts: 0,
    max_attempts: 3,
    detail: "",
    error: null,
    payload: {},
    result: {},
    // `JobOut.created_at` is not nullable — the row is stamped on insert. The fixture used to say
    // null, which the `as Job` cast hid.
    created_at: "2026-07-28T10:00:00Z",
    started_at: null,
    finished_at: null,
    ...patch,
  };
}

function Toasts() {
  useJobToasts();
  return null;
}

/** Mounts the hook and returns a way to make the next poll return something different.
 *
 *  `poll` waits for the data to be COMMITTED, not merely requested. Waiting only for the request lets
 *  the first two polls coalesce into one render, so the hook seeds on the second one and is
 *  correctly silent — a green-looking harness that proves nothing.
 */
async function renderToasts(first: Job[] = []) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  getJobs.mockResolvedValue(first);
  render(
    <QueryClientProvider client={client}>
      <Toasts />
    </QueryClientProvider>,
  );

  const settled = async (jobs: Job[]) => {
    await waitFor(() =>
      expect(client.getQueryData(["jobs", "activity"])).toEqual(jobs),
    );
    // One extra flush, so the effect that seeds `seen` has run against this data.
    await act(async () => {});
  };
  await settled(first);

  return {
    poll: async (jobs: Job[]) => {
      getJobs.mockResolvedValue(jobs);
      await act(async () => {
        await client.refetchQueries({ queryKey: ["jobs", "activity"] });
      });
      await settled(jobs);
    },
  };
}

beforeEach(() => {
  getJobs.mockReset();
  getJobs.mockResolvedValue([]);
  getJobCatalog.mockReset();
  getJobCatalog.mockResolvedValue([]);
  toastStarted.mockClear();
  toastSuccess.mockClear();
  toastError.mockClear();
  toastDismiss.mockClear();
});

describe("useJobToasts", () => {
  beforeEach(() => {
    getJobCatalog.mockResolvedValue([
      { kind: "backup.take", label: "Back up the database" },
    ]);
  });

  it("announces work that started and ended between two idle polls", async () => {
    const { poll } = await renderToasts([job({ id: 1, status: "done" })]);

    await poll([job({ id: 2, status: "done", detail: "Removed 2 rows" })]);
    await waitFor(() => expect(toastSuccess).toHaveBeenCalled());
  });

  it("stays silent on the first poll, however much history it loads", async () => {
    // Otherwise opening any page announces every job the server ran yesterday. This — not the shape
    // of jobTransitions — is what keeps first load quiet, so it has to be asserted here.
    await renderToasts([
      job({ id: 1, status: "done" }),
      job({ id: 2, status: "done" }),
      job({ id: 3, status: "failed", error: "Plex is down" }),
    ]);

    await waitFor(() => expect(getJobCatalog).toHaveBeenCalled());
    expect(toastSuccess).not.toHaveBeenCalled();
    expect(toastError).not.toHaveBeenCalled();
    expect(toastStarted).not.toHaveBeenCalled();
  });

  it("announces a job that finished between two polls", async () => {
    // The idle poll is 30s and most jobs finish in well under a second, so the queue is routinely
    // read for the first time AFTER the work is done. That is the common case for "I disabled someone
    // and the cleanup ran", and it used to produce no toast at all.
    const { poll } = await renderToasts();

    await poll([job({ id: 7, status: "done", detail: "Removed 2 rows" })]);

    await waitFor(() =>
      expect(toastSuccess).toHaveBeenCalledWith("Back up the database", {
        id: "job-7-ended",
        description: "Removed 2 rows",
      }),
    );
  });

  it("announces a failure the same way", async () => {
    const { poll } = await renderToasts();

    await poll([job({ id: 8, status: "failed", error: "Plex is down" })]);

    await waitFor(() =>
      expect(toastError).toHaveBeenCalledWith("Back up the database", {
        id: "job-8-ended",
        description: "Plex is down",
      }),
    );
  });

  it("says a job started, then says how it ended — not both at once", async () => {
    const { poll } = await renderToasts();

    await poll([job({ id: 9, status: "running" })]);
    await waitFor(() => expect(toastStarted).toHaveBeenCalledTimes(1));
    expect(toastStarted).toHaveBeenCalledWith(
      "Back up the database…",
      expect.objectContaining({ id: "job-9", duration: 5_000 }),
    );
    expect(toastSuccess).not.toHaveBeenCalled();

    await poll([job({ id: 9, status: "done", detail: "All good" })]);
    await waitFor(() => expect(toastSuccess).toHaveBeenCalledTimes(1));
    // The first message is taken down if it is still up, rather than stacking a second card on it.
    expect(toastDismiss).toHaveBeenCalledWith(toastStarted.mock.calls[0]?.[1].id);
    expect(toastStarted).toHaveBeenCalledTimes(1);
  });

  it("takes the first message down when the job fails, too", async () => {
    const { poll } = await renderToasts();

    await poll([job({ id: 14, status: "running" })]);
    await waitFor(() => expect(toastStarted).toHaveBeenCalledTimes(1));

    await poll([job({ id: 14, status: "failed", error: "Plex is down" })]);
    await waitFor(() => expect(toastError).toHaveBeenCalledTimes(1));
    expect(toastDismiss).toHaveBeenCalledWith(toastStarted.mock.calls[0]?.[1].id);
  });

  it("does not pop a spinner toast for a job the timer started, only for work someone asked for", async () => {
    // A privacy sync fires every 30 minutes on its own cron; its spinner toast landed on whatever
    // page was open and covered it. The header badge still shows it running.
    const { poll } = await renderToasts();

    await poll([job({ id: 10, kind: "privacy.sync", status: "running", payload: { scheduled: true } })]);
    await act(async () => {});
    expect(toastStarted).not.toHaveBeenCalled();

    await poll([job({ id: 11, kind: "privacy.sync", status: "running", payload: {} })]);
    await waitFor(() => expect(toastStarted).toHaveBeenCalledTimes(1));
  });

  it("does not pop a spinner toast for a library read Shortlist queued by itself", async () => {
    // Plex reconnecting queues one, many times a day. Its spinner sat on the page's main button.
    const { poll } = await renderToasts();

    await poll([job({ id: 12, kind: "library.index", status: "running", payload: { automatic: true, connected: true } })]);
    await act(async () => {});
    expect(toastStarted).not.toHaveBeenCalled();

    await poll([job({ id: 13, kind: "library.index", status: "running", payload: { full: true } })]);
    await waitFor(() => expect(toastStarted).toHaveBeenCalledTimes(1));
  });
});

describe("useJobToasts — not announcing the same decision twice", () => {
  beforeEach(() => {
    getJobCatalog.mockResolvedValue([
      { kind: "user.cleanup", label: "Remove a disabled person's rows" },
    ]);
  });

  it("stays quiet when a per-user job SUCCEEDS — the page already said so by name", async () => {
    // Turning someone off already toasts "Turning off sarah…" then "sarah is off". Adding "Remove a
    // disabled person's rows · Removed 0 row(s) for sarah" is a second, vaguer toast for one
    // decision, naming the machinery instead of the person.
    const { poll } = await renderToasts();

    await poll([
      job({
        id: 5,
        kind: "user.cleanup",
        status: "done",
        detail: "Removed 0 row(s)",
      }),
    ]);

    expect(toastSuccess).not.toHaveBeenCalled();
  });

  it("stays quiet for the queued steps of turning a person off, but not for another change", async () => {
    const { poll } = await renderToasts();

    await poll([
      job({
        id: 5,
        kind: "assistant.converge",
        status: "done",
        payload: { steps: [{ kind: "user.cleanup" }, { kind: "privacy.sync" }] },
      }),
    ]);
    expect(toastSuccess).not.toHaveBeenCalled();

    await poll([job({ id: 6, kind: "assistant.converge", status: "done", payload: { steps: [{ kind: "privacy.sync" }] } })]);
    expect(toastSuccess).toHaveBeenCalledTimes(1);
  });

  it("puts up no spinner toast for a per-user job, since nothing would say how it ended", async () => {
    const { poll } = await renderToasts();

    await poll([job({ id: 7, kind: "user.cleanup", status: "queued" })]);
    await poll([job({ id: 7, kind: "user.cleanup", status: "running" })]);
    await poll([job({ id: 7, kind: "user.cleanup", status: "done" })]);
    await act(async () => {});

    expect(toastStarted).not.toHaveBeenCalled();
  });

  it("still announces a per-user job that FAILS", async () => {
    // Nothing else would ever tell you the cleanup didn't work.
    const { poll } = await renderToasts();

    await poll([
      job({
        id: 6,
        kind: "user.cleanup",
        status: "failed",
        error: "Plex is down",
      }),
    ]);

    await waitFor(() => expect(toastError).toHaveBeenCalled());
  });
});
