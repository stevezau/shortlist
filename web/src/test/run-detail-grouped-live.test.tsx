import { run, expandRows, renderDetail, resetWithTwoRows, getRun, getRunLog } from "@/test/run-detail-support";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";
import type { RunLogEntry, RunDetail } from "@/lib/types";

describe("RunDetailPage — grouped by library", () => {
  beforeEach(resetWithTwoRows);

  it("filters the log down to Plex writes, and says what it hid", async () => {
    getRun.mockResolvedValue(run([]));
    getRunLog.mockResolvedValue([
      {
        seq: 0,
        ts: "2026-07-15T04:18:05Z",
        run_id: 2,
        user: "guest",
        stage: "curating",
        counts: {},
      },
      {
        seq: 1,
        ts: "2026-07-15T04:18:06Z",
        run_id: 2,
        user: "Shortlist",
        stage: "filters",
        counts: { done: 2, total: 5 },
      },
    ]);

    renderDetail("?tab=log");
    await screen.findByText(/curating with AI/);

    await userEvent.click(screen.getByRole("button", { name: "Plex writes" }));

    // Scoped to the log box: the phase timeline above it is always on now, and it names the same
    // phases — so an unscoped query matches both and proves nothing about the filter.
    const log = within(screen.getByRole("log", { name: /Run activity log/i }));
    expect(log.getByText(/merging share filters/)).toBeInTheDocument();
    expect(log.queryByText(/curating with AI/)).toBeNull();
    expect(screen.getByText("1 of 2 lines")).toBeInTheDocument();
  });

  it("explains an empty log rather than implying the feature is broken", async () => {
    // A run from before activity logs were stored has an empty tab through no fault of its own.
    getRun.mockResolvedValue(run([]));
    getRunLog.mockResolvedValue([]);

    renderDetail("?tab=log");

    expect(
      await screen.findByText(/No activity recorded for this run/i),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Older runs have no stored log/i),
    ).toBeInTheDocument();
  });

  it("shows an error with retry when the log fetch fails, instead of reading as 'no log'", async () => {
    // Issue 7.7: a failed GET /runs/:id/log rendered exactly the same "No activity recorded" empty
    // state as a run that genuinely has no log — indistinguishable, and with no way to retry.
    getRun.mockResolvedValue(run([]));
    getRunLog.mockRejectedValue(new Error("network error"));

    renderDetail("?tab=log");

    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.queryByText(/No activity recorded for this run/i)).toBeNull();
    expect(
      screen.getByRole("button", { name: /Try again/i }),
    ).toBeInTheDocument();
  });

  it("names the phase a still-running run is actually in", async () => {
    // The complaint this whole tab exists for: every person shows "done" and the run still says
    // running, with nothing anywhere saying what it is doing.
    getRun.mockResolvedValue({
      ...run([]),
      finished_at: null,
      status: "running",
    });
    getRunLog.mockResolvedValue([
      {
        seq: 0,
        ts: "2026-07-15T04:18:05Z",
        run_id: 2,
        user: "Shortlist",
        stage: "converging",
        counts: {},
      },
    ]);

    renderDetail("");

    await expandRows();

    expect(await screen.findByText(/Finishing up/)).toBeInTheDocument();
    // Named in the header AND in Overview's latest-activity panel — both answer "what is it
    // doing right now", so both carry it.
    expect(
      screen.getAllByText("checking for stranded rows").length,
    ).toBeGreaterThan(0);
  });

  it("counts people mid-run instead of claiming a run 1-of-3 in is finishing up", async () => {
    // Run #10 (2026-08-17): the header read "Finishing up · getting ready: reading your libraries"
    // while the Rows tab beside it read "9 of 46 people done". `preparing` is the newest SERVER
    // line for the whole per-user stretch, so reading back to it reported the index build long
    // after it ended — under a lead-in that said the run was nearly over.
    const base = run([]);
    getRun.mockResolvedValue({
      ...base,
      finished_at: null,
      status: "running",
      // The roster the run declared, and the one person it has reported on — the same two fields
      // the Rows tab counts, so the header cannot disagree with the card beside it.
      stats: {
        ...base.stats,
        expected_users: [
          { slug: "guest" },
          { slug: "sarah" },
          { slug: "mike" },
        ],
      },
    });
    getRunLog.mockResolvedValue(
      [
        { user: "guest", stage: "queued" },
        { user: "sarah", stage: "queued" },
        { user: "mike", stage: "queued" },
        { user: "Shortlist", stage: "preparing" },
        // Neither of these is a person: the index narrates under the section title and a shared row
        // under `shared_<row>`. Counting log subjects made them two extra people.
        { user: "Movies", stage: "indexed" },
        { user: "shared_popular", stage: "delivering" },
        { user: "guest", stage: "done" },
        { user: "sarah", stage: "curating" },
      ].map((line, seq) => ({
        seq,
        ts: "2026-08-17T03:30:00Z",
        run_id: 2,
        counts: {},
        ...line,
      })),
    );

    renderDetail("");

    expect(
      await screen.findByText("building rows: 1 of 3 people done"),
    ).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Building your rows" })).toBeVisible();
    expect(screen.queryByText(/Finishing up/)).toBeNull();
  });

  /** A run mid-flight with sarah not finished yet, whose latest live-log line is `line`. */
  function sarahMidRun(line: Pick<RunLogEntry, "stage" | "counts">) {
    const base = run([]);
    getRun.mockResolvedValue({
      ...base,
      finished_at: null,
      status: "running",
      stats: { ...base.stats, expected_users: [{ slug: "sarah" }] },
      // The API synthesises a `pending` entry for anyone not finished yet.
      users: [
        {
          ...base.users[0]!,
          username: "sarah",
          slug: "sarah",
          display_name: "sarah",
          status: "pending",
        },
      ],
    });
    getRunLog.mockResolvedValue([
      { seq: 1, ts: "2026-08-17T03:30:00Z", run_id: 2, user: "sarah", ...line },
    ]);
  }

  it("tells you what a person's row is getting while it is being written", async () => {
    // An in-place update on a big library runs for minutes (Plex removes titles one at a time).
    // "writing the row to Plex" alone could not say whether that was a new row or ten titles being
    // swapped, so the panel reads the pending change off the live log.
    sarahMidRun({
      stage: "delivering",
      counts: { row: "Picked", library: "TV Shows", adding: 10, removing: 3 },
    });

    renderDetail("");
    await expandRows();

    expect(
      await screen.findByText(
        "writing the row to Plex: Picked · TV Shows · adding 10 titles · removing 3 titles…",
      ),
    ).toBeInTheDocument();
  });

  it("names only the row for a person's other stages", async () => {
    // The counts are shown for a row's pending write only. Earlier stages' tallies are noise in a
    // one-line status; the full detail is in the run log.
    sarahMidRun({ stage: "curating", counts: { candidates: 160, row: "Picked" } });

    renderDetail("");
    await expandRows();

    expect(
      await screen.findByText("curating with AI: Picked…"),
    ).toBeInTheDocument();
  });

  it("says what the run is doing for each person still in progress", async () => {
    // "43 of 46 people done" with "sam — writing the row to Plex" in the sidebar for
    // minutes: neither said which row, which library, or whether it was waiting on someone else.
    const base = run([]);
    const pending = (slug: string, display_name: string) => ({
      ...base.users[0]!,
      slug,
      username: slug,
      display_name,
      status: "pending",
    });
    getRun.mockResolvedValue({
      ...base,
      finished_at: null,
      status: "running",
      stats: {
        ...base.stats,
        expected_users: [{ slug: "guest" }, { slug: "sam" }, { slug: "mike" }],
      },
      users: [base.users[0]!, pending("sam", "Samantha"), pending("mike", "")],
    });
    getRunLog.mockResolvedValue(
      [
        { user: "sam", stage: "queued" },
        { user: "mike", stage: "queued" },
        { user: "guest", stage: "done" },
        { user: "mike", stage: "delivering", counts: { row: "Picked", picks: 20 } },
        { user: "sam", stage: "delivering", counts: { row: "Picked", picks: 20 } },
        {
          user: "sam",
          stage: "delivering",
          counts: { row: "Because you watched Dune", library: "TV Shows", adding: 3, removing: 2 },
        },
      ].map((line, seq) => ({
        seq,
        ts: "2026-08-17T03:30:00Z",
        run_id: 2,
        counts: {},
        ...line,
      })),
    );

    renderDetail("");

    const list = await screen.findByRole("list", { name: "In progress" });
    const people = within(list).getAllByRole("listitem");
    expect(within(people[0]!).getByText("Samantha")).toBeVisible();
    expect(people[0]).toHaveTextContent("Because you watched Dune");
    expect(within(people[0]!).getByText(/adding 3 titles · removing 2 titles/)).toBeVisible();
    expect(within(people[1]!).getByText("mike")).toBeVisible();
    expect(people[1]).toHaveTextContent("Waiting for Plex");
  });

  it("falls back to the flat pick list for legacy runs with no breakdown", async () => {
    // A legacy run has no per-library breakdown, but its picks still render as a plain list.
    getRun.mockResolvedValue({
      ...run([]),
      users: [
        {
          username: "Guest",
          display_name: "Guest",
          slug: "guest",
          rows_considered: { picked: "due" },
          status: "ok",
          error: null,
          reason: null,
          duration_ms: 1000,
          llm_tokens: 0,
          llm_tokens_by_step: {},
          exa_searches: 0,
          has_trace: false,
          diff: {},
          // A legacy run predates per-row cost measurement — "not recorded", never 0s.
          cost: null,
          picks: [
            {
              rank: 1,
              rating_key: 0,
              title: "Old Title",
              reason: "legacy",
              seed_title: null,
              sources: [],
              affinity: null,
            },
          ],
          breakdown: [],
        },
      ],
    } as RunDetail);

    renderDetail();

    await expandRows();

    expect((await screen.findAllByText("Old Title"))[0]).toBeInTheDocument();
  });

  it("shows a legend and explains removed titles instead of a bare count", async () => {
    getRun.mockResolvedValue(
      run([
        {
          row_slug: "picked",
          row_title: "✨ Picked for You",
          library_key: "1",
          library_title: "Movies",
          added: ["Fresh One"],
          removed: ["Old One", "Older One"],
          kept: [],
          deleted: [],
          created: false,
          picks: [
            {
              rank: 1,
              rating_key: 0,
              title: "Fresh One",
              reason: "new pick",
              seed_title: "X",
              sources: [],
              affinity: null,
            },
          ],
        },
      ]),
    );

    renderDetail();

    await expandRows();
    await screen.findAllByText("Fresh One");

    // The key explains every visual cue the results use, so nothing needs a hover to decode.
    expect(screen.getByText(/What changed/i)).toBeInTheDocument();
    expect(screen.getByText("New this run")).toBeInTheDocument();
    expect(screen.getByText("Kept from last run")).toBeInTheDocument();
    expect(screen.getByText("Rotated out for variety")).toBeInTheDocument();
    expect(screen.getByText("Top picks")).toBeInTheDocument();

    // getByText matches a TEXT NODE, so every assertion above passes even when the legend's
    // accessible text runs two labels together — which is exactly what JSX does to
    // `<span>Title</span>` followed by bare text on the next line: the newline adjacent to the tag
    // is dropped, giving "TitleRotated out for variety". Flexbox `gap` hides it visually, so this is
    // a screen-reader and copy-paste defect rather than a layout one, and only a textContent
    // assertion can see it at all.
    const legend = screen.getByText(/What changed/i).parentElement!;
    expect(legend.textContent).toContain("Title Rotated out for variety");
    expect(legend.textContent).toContain("#1-3 Top picks");

    // The removed count comes with the reason, not as a bare scary number.
    expect(screen.getByText(/2 removed/)).toBeInTheDocument();
    expect(
      screen.getByText(/made room for the new picks above/i),
    ).toBeInTheDocument();
  });
});
