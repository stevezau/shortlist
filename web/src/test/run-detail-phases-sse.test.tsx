import { run, expandRows, renderDetail, getRun, getUsers, getRunLog, listCollections, FakeEventSource } from "@/test/run-detail-support";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";
import type { RunLogEntry } from "@/lib/types";

describe("RunDetail — where the phase breakdown lives", () => {
  beforeEach(() => {
    getRun.mockReset();
    getUsers.mockReset();
    getRunLog.mockReset();
    getUsers.mockResolvedValue([]);
    listCollections.mockResolvedValue([
      { slug: "picked", name: "✨ {library_name} Picked for You" },
      { slug: "gems", name: "💎 Hidden Gems" },
    ]);
    // Real TAIL_STAGES with a gap between them — the breakdown renders nothing without them.
    getRunLog.mockResolvedValue([
      {
        seq: 1,
        ts: "2026-07-30T03:30:00Z",
        level: "info",
        message: "run · Shortlist · users_done",
        stage: "users_done",
      },
      {
        seq: 2,
        ts: "2026-07-30T03:30:30Z",
        level: "info",
        message: "run · Shortlist · ordering",
        stage: "ordering",
      },
      {
        seq: 3,
        ts: "2026-07-30T03:32:00Z",
        level: "info",
        message: "run · Shortlist · finished",
        stage: "finished",
      },
    ] as unknown as RunLogEntry[]);
  });

  it("keeps the headline tiles on the People tab but not the phase breakdown", async () => {
    // The tiles are the run's summary. "Where the time went" is read off the log's own timings and
    // answers a question you're asking while reading the log — not while scanning people.
    getRun.mockResolvedValue(run([]));

    renderDetail("");

    await expandRows();

    await screen.findByRole("tab", { name: /Log/i });
    expect(screen.queryByText(/Where the time went/i)).toBeNull();
  });

  it("shows the phase breakdown on the Log tab, collapsed behind its headline", async () => {
    getRun.mockResolvedValue(run([]));

    renderDetail("?tab=log");

    // The number says what it measures — the tail — rather than competing with the run's own
    // Duration tile for "the" total. 03:30:00 to 03:32:00 is two minutes.
    const headline = await screen.findByText(/after the last person finished/i);
    // Scoped to the card: the log panel below renders the same stage labels for its own lines, so an
    // unscoped query matches those and proves nothing about this card.
    const card = headline.closest("div[class*='rounded']") as HTMLElement;
    // users_done 03:30:00 -> finished 03:32:00. The number is the whole point of the collapsed state,
    // so assert the value, not just that some text is present.
    expect(within(card).getByText("2m")).toBeInTheDocument();
    expect(within(card).queryByText(/ordering rows/i)).toBeNull();

    await userEvent.click(screen.getByRole("button", { name: /time went/i }));
    expect(within(card).getByText(/ordering rows/i)).toBeInTheDocument();
  });

  it("never shows a marker as a phase — 'all people done' has no duration", async () => {
    // It is a MOMENT, not work: its "duration" is the gap to the next stage, which is ~0 by
    // definition, so it rendered an empty bar labelled "0s" that looked like a bug.
    getRun.mockResolvedValue(run([]));

    renderDetail("?tab=log");

    const headline = await screen.findByText(/after the last person finished/i);
    const card = headline.closest("div[class*='rounded']") as HTMLElement;
    await userEvent.click(screen.getByRole("button", { name: /time went/i }));

    expect(within(card).queryByText(/all people done/i)).toBeNull();
    expect(within(card).queryByText(/run finished/i)).toBeNull();
  });
});

describe("RunDetail — SSE stage events only refetch THIS run (issue 7.6)", () => {
  beforeEach(() => {
    getRun.mockReset();
    getUsers.mockReset();
    getRunLog.mockReset();
    getUsers.mockResolvedValue([]);
    listCollections.mockResolvedValue([
      { slug: "picked", name: "✨ {library_name} Picked for You" },
      { slug: "gems", name: "💎 Hidden Gems" },
    ]);
    getRunLog.mockResolvedValue([]);
    FakeEventSource.instances = [];
  });

  it("does not refetch when the stage event belongs to a different run", async () => {
    // Sitting on finished run #2 while another run (#40) streams its own stage events used to
    // refetch #2 on every single one of them — `onRunUserStage` had no run_id guard at all, unlike
    // `onRunFinished` right below it, which correctly checked `event.run_id === runId`.
    getRun.mockResolvedValue(run([]));
    renderDetail("");
    await expandRows();
    await screen.findAllByText("People");

    const callsBefore = getRun.mock.calls.length;
    const source = FakeEventSource.instances.at(-1);
    // act() flushes the invalidation a wrong handler would queue, so the absence below is checked
    // after the refetch would already have started rather than after an arbitrary sleep.
    await act(async () => {
      source?.emit("run.user.stage", {
        user: "someoneelse",
        stage: "curating",
        counts: {},
        run_id: 999, // this page is showing run #2
      });
    });
    expect(getRun.mock.calls.length).toBe(callsBefore);
  });

  it("does refetch on a stage event for this run", async () => {
    getRun.mockResolvedValue(run([]));
    renderDetail("");
    await expandRows();
    await screen.findAllByText("People");

    const callsBefore = getRun.mock.calls.length;
    const source = FakeEventSource.instances.at(-1);
    source?.emit("run.user.stage", {
      user: "guest",
      stage: "curating",
      counts: {},
      run_id: 2, // this page is showing run #2
    });

    await waitFor(() =>
      expect(getRun.mock.calls.length).toBeGreaterThan(callsBefore),
    );
  });

  it("re-reads the activity log when this run finishes", async () => {
    // The warnings and errors a run logs reach its log through the log endpoint only — the SSE stage
    // stream carries narration. Without a re-read, someone who watched the run live never saw one.
    getRun.mockResolvedValue(run([]));
    renderDetail("");
    await expandRows();
    await screen.findAllByText("People");

    const logReads = getRunLog.mock.calls.length;
    FakeEventSource.instances.at(-1)?.emit("run.finished", { run_id: 2, status: "ok" });

    await waitFor(() =>
      expect(getRunLog.mock.calls.length).toBeGreaterThan(logReads),
    );
  });
});

describe("RunDetailPage — a queued run has not started", () => {
  it("says it is waiting, not that it started and is still running", async () => {
    // `runs.started_at` is the INSERT default — stamped when the run was ASKED for. The header read
    // "started <time> · still running" directly under a badge saying "Queued", and because the Rows
    // page's Run button navigates straight here, that contradiction was the first thing you saw
    // after pressing it.
    getRun.mockResolvedValue({
      ...run([]),
      status: "queued",
      started_at: "2026-07-15T04:18:00Z",
      // NULL, because status and `began_at` are written in the same commit — a queued run has never
      // had one. Set, this fixture described a state the code cannot produce, and the assertion
      // below would have passed with the queued branch deleted.
      began_at: null,
      finished_at: null,
      users: [],
      stats: {},
    });
    renderDetail();
    await expandRows();

    const header = (await screen.findByRole("heading", { level: 1 })).closest("header")!;
    expect(within(header).getByText(/waiting to start/i)).toBeInTheDocument();
    expect(screen.queryByText(/still running/i)).toBeNull();
  });

  it("still says 'still running' for a run that genuinely is", async () => {
    getRun.mockResolvedValue({
      ...run([]),
      status: "running",
      finished_at: null,
    });
    renderDetail();
    await expandRows();

    expect(await screen.findByText(/still running/i)).toBeInTheDocument();
    expect(screen.queryByText(/waiting to start/i)).toBeNull();
  });
});
