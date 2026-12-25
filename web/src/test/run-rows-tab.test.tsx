import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";

import { RunRowsTab } from "@/components/runs/run-rows-tab";
import type { RunDetail, RunUserResult } from "@/lib/types";

const CONFIG_NAMES = {
  picked: "✨ {library_name} Picked for You",
  because: "🎯 Because you watched {top_seed}",
  popular: "👥 Popular {library_name} on Home Server",
};

const pick = (rank: number, title: string, reason = "") => ({
  rank,
  title,
  reason,
  // 0 = the pipeline never matched this title to a library item, so no poster is requested.
  rating_key: 0,
  seed_title: null,
  sources: [],
  affinity: 1,
  year: null,
  rating: null,
});

function user(overrides: Partial<RunUserResult> = {}): RunUserResult {
  return {
    username: "sarah",
    display_name: "Sarah",
    slug: "sarah",
    status: "ok",
    error: null,
    reason: null,
    duration_ms: 100,
    llm_tokens: 0,
    llm_tokens_by_step: {},
    exa_searches: 0,
    diff: {},
    picks: [],
    breakdown: [],
    has_trace: true,
    rows_considered: { picked: "due", because: "not_due" },
    ...overrides,
  } as unknown as RunUserResult;
}

/** Live run 41: one row selected, delivered to two libraries, for two people. */
function run(overrides: Partial<RunDetail> = {}): RunDetail {
  return {
    id: 41,
    trigger: "manual",
    status: "ok",
    started_at: "2026-08-13T06:43:00Z",
    finished_at: "2026-08-13T07:13:00Z",
    dry_run: false,
    stats: {},
    error: null,
    promotion_blockers: [],
    shared_rows: [],
    users: [
      user({
        breakdown: [
          {
            row_slug: "picked",
            row_title: "✨ Movies Picked for You",
            library_key: "1",
            library_title: "Movies",
            added: ["Sicario"],
            removed: [],
            kept: [],
            deleted: [],
            created: false,
            picks: [pick(1, "Sicario", "you finished Wind River")],
          },
          {
            row_slug: "picked",
            row_title: "✨ TV Shows Picked for You",
            library_key: "2",
            library_title: "TV Shows",
            added: ["The Bear"],
            removed: [],
            kept: [],
            deleted: [],
            created: false,
            picks: [pick(1, "The Bear")],
          },
        ],
      }),
      user({ slug: "mike", display_name: "Mike", breakdown: [] }),
    ],
    ...overrides,
  } as unknown as RunDetail;
}

function renderTab(
  detail: RunDetail = run(),
  opts: { focusUser?: string } = {},
) {
  return render(
    <MemoryRouter>
      <RunRowsTab
        run={detail}
        titles={CONFIG_NAMES}
        idBySlug={new Map([["sarah", 1]])}
        focusUser={opts.focusUser}
      />
    </MemoryRouter>,
  );
}

describe("RunRowsTab", () => {
  it("shows only the row the run ran, and names the rest as not in it", () => {
    // The complaint: one row was selected, but the page listed every row that exists — so a scoped
    // run looked like it had touched rows the operator never chose.
    renderTab();

    expect(screen.getAllByText("✨ Movies Picked for You").length).toBeGreaterThan(0);
    expect(
      screen.queryByText("🎯 Because you watched"),
    ).not.toBeInTheDocument();
    expect(screen.getByText(/1 row wasn.t in this run/i)).toBeInTheDocument();
  });

  it("lets the row title take the full card width on a phone, with status and actions wrapping under it", () => {
    // jsdom has no layout, so pin the classes: a zero flex-basis let the title be squeezed to one word
    // per line beside the status badge at 320px.
    renderTab();

    const header = screen.getByRole("button", { name: /Picked for You/ });
    expect(header).toHaveClass("basis-full");
    expect(header).toHaveClass("sm:basis-0");
  });

  it("fills {library_name} in the row header with each library, never a placeholder chip", () => {
    // The header spans every library the row built, so it names one title per library instead of
    // drawing the token as a "library name" chip.
    renderTab();

    const header = screen.getByRole("button", { name: /Picked for You/ });
    expect(within(header).getByText("✨ Movies Picked for You")).toBeInTheDocument();
    expect(within(header).getByText("✨ TV Shows Picked for You")).toBeInTheDocument();
    expect(header.textContent).toContain("✨ Movies Picked for You, ✨ TV Shows Picked for You");
    expect(within(header).queryByText("library name")).toBeNull();
    expect(within(header).queryByText(/\{library_name\}/)).toBeNull();
  });

  it("says which of the rows left out of the run were out of season", async () => {
    const detail = run();
    detail.users = detail.users.map((u) => ({
      ...u,
      rows_considered: { ...u.rows_considered, because: "out_of_season" },
    }));
    renderTab(detail);

    await userEvent.click(screen.getByRole("button", { name: "Show" }));

    expect(screen.getByText(/Because you watched \(out of season\)/)).toBeInTheDocument();
  });

  it("opens the row a deep-linked person is in, with them selected", () => {
    // `?user=` is built by every "Run #NN" link on a person's page. It outlived the People tab that
    // read it: the link was still constructed, nothing consumed it, and clicking it landed you on
    // the top of a run with forty other people in it.
    renderTab(run(), { focusUser: "sarah" });

    expect(screen.getAllByText("Sarah").length).toBeGreaterThan(1);
    expect(screen.getByText("Sicario")).toBeInTheDocument();
  });

  it("opens a single-row run and shows the picks, not just the names", () => {
    // The regression this replaces: expanding a row gave 46 names, a status and a Trace link, so
    // you could see WHO ran but never what they got without leaving the page. It now renders through
    // the People tab's own panel, so the libraries are TABS and the first one's picks are showing.
    renderTab();

    // Twice on purpose: once in the person list, once in the panel header that names whose result
    // is on screen. That header is also where the "How we picked" button lives — hoisting the button
    // without it left the button floating above the picks, belonging to nothing.
    expect(screen.getAllByText("Sarah")).toHaveLength(2);
    expect(screen.getByText("Sicario")).toBeInTheDocument();
    // The libraries are a segmented control in the reused panel, so only the first one's picks are
    // on screen and the other is one click away.
    const libraries = screen.getByRole("group", { name: /librar/i });
    expect(
      within(libraries).getByRole("button", { name: /TV Shows/ }),
    ).toBeInTheDocument();
  });

  it("names the panel by the person whose tab controls it", () => {
    renderTab(run(), { focusUser: "sarah" });

    const tab = screen.getByRole("tab", { name: /Sarah/ });
    const panel = screen.getByRole("tabpanel", { name: /Sarah/ });
    expect(tab).toHaveAttribute("aria-controls", panel.id);
    expect(panel).toHaveAttribute("aria-labelledby", tab.id);
  });

  it("gives the person list the search the People tab has, once there are enough people", () => {
    // Reusing `UserTabs` rather than a thinner list of names is what keeps the two tabs one design —
    // and it only offers a search box above ten people, which is the case that needs it.
    renderTab(
      run({
        users: Array.from({ length: 12 }, (_, i) =>
          user({ slug: `p${i}`, display_name: `Person ${i}` }),
        ),
      }),
    );

    expect(
      screen.getByLabelText(/Search people in this run/i),
    ).toBeInTheDocument();
  });

  it("switches the picks panel when another person is chosen", async () => {
    renderTab();
    expect(screen.getByText("Sicario")).toBeInTheDocument();

    await userEvent.click(screen.getByText("Mike"));

    // Mike built nothing for this row, so Sarah's picks must not linger under his name — and his
    // own `picks` are dropped, because the API cannot split them per row.
    expect(screen.queryByText("Sicario")).not.toBeInTheDocument();
  });

  it("gives a shared row the same panel, minus the person picker", async () => {
    renderTab(
      run({
        users: [user({ rows_considered: { picked: "not_due" } })],
        shared_rows: [
          {
            collection_slug: "popular",
            row_title: "👥 Popular Movies on Home Server",
            status: "ok",
            error: null,
            reason: null,
            duration_ms: 64000,
            llm_tokens: 0,
            llm_tokens_by_step: {},
            exa_searches: 0,
            diff: { added: ["Dune"], removed: [] },
            picks: [pick(1, "Dune")],
            breakdown: [
              {
                row_slug: "popular",
                row_title: "👥 Popular Movies on Home Server",
                library_key: "1",
                library_title: "Movies",
                added: ["Dune"],
                removed: [],
                kept: [],
                deleted: [],
                created: false,
                picks: [pick(1, "Dune", "11 people watched it")],
              },
            ],
            has_trace: true,
          },
        ],
      } as unknown as Partial<RunDetail>),
    );

    expect(screen.getByText("👥 Popular Movies on Home Server")).toBeInTheDocument();
    // One library here, so no tab strip — with two it switches instead of stacking, which is what
    // kept a 40-pick row from scrolling for pages.
    expect(screen.getByText("Dune")).toBeInTheDocument();
    // No person picker — there is nobody to choose.
    expect(screen.queryByText("Sarah")).not.toBeInTheDocument();
    // Trace sits on the row, because the row is the thing it traces.
    expect(screen.getByRole("link", { name: /trace/i })).toHaveAttribute(
      "href",
      "/runs/41/trace/row/popular",
    );
  });

  it("notes a removed duplicate of a shared row quietly, never as a deleted row", () => {
    renderTab(
      run({
        users: [user({ rows_considered: { picked: "not_due" } })],
        shared_rows: [
          {
            collection_slug: "popular",
            row_title: "👥 Popular Movies on Home Server",
            status: "ok",
            error: null,
            reason: null,
            duration_ms: 64000,
            llm_tokens: 0,
            llm_tokens_by_step: {},
            exa_searches: 0,
            diff: { duplicates_removed: ["👥 Popular Movies on Home Server"] },
            picks: [pick(1, "Dune")],
            breakdown: [
              {
                row_slug: "popular",
                row_title: "👥 Popular Movies on Home Server",
                library_key: "1",
                library_title: "Movies",
                added: [],
                removed: [],
                kept: ["Dune"],
                deleted: [],
                duplicates_removed: ["👥 Popular Movies on Home Server"],
                created: false,
                picks: [pick(1, "Dune", "11 people watched it")],
              },
            ],
            has_trace: true,
          },
        ],
      } as unknown as Partial<RunDetail>),
    );

    const note = screen.getByText(/removed a duplicate copy of this row/i);
    expect(note).toHaveTextContent("👥 Popular Movies on Home Server");
    // The row is still live, with its picks right beside this — so no alarm colour and no "deleted".
    expect(note).not.toHaveClass("text-destructive-text");
    expect(screen.queryByText(/deleted/i)).not.toBeInTheDocument();
  });

  it("explains a failed shared row in words, with the raw text and a copy button", () => {
    renderTab(
      run({
        users: [user({ rows_considered: { picked: "not_due" } })],
        shared_rows: [
          {
            collection_slug: "popular",
            row_title: "👥 Popular Movies on Home Server",
            status: "error",
            error: "KeyError: 'ratingKey'",
            reason: null,
            duration_ms: 0,
            llm_tokens: 0,
            llm_tokens_by_step: {},
            exa_searches: 0,
            diff: {},
            picks: [],
            breakdown: [],
            has_trace: false,
          },
        ],
      } as unknown as Partial<RunDetail>),
    );

    const alert = screen.getByRole("alert");
    expect(within(alert).getByText("Couldn’t build this shared row. See the log for the error.")).toBeInTheDocument();
    expect(within(alert).getByText("KeyError: 'ratingKey'")).toBeInTheDocument();
    expect(within(alert).getByRole("button", { name: "Copy for GitHub issue" })).toBeInTheDocument();
  });

  it("explains a shared row that built nothing", () => {
    renderTab(
      run({
        users: [user({ rows_considered: { picked: "not_due" } })],
        shared_rows: [
          {
            collection_slug: "popular",
            row_title: "👥 Popular Movies on Home Server",
            status: "skipped",
            error: null,
            reason:
              "A shared row needs at least 2 people with overlapping viewing.",
            duration_ms: 0,
            llm_tokens: 0,
            llm_tokens_by_step: {},
            exa_searches: 0,
            diff: {},
            picks: [],
            breakdown: [],
            has_trace: false,
          },
        ],
      } as unknown as Partial<RunDetail>),
    );

    expect(
      screen.getByText(/needs at least 2 people with overlapping viewing/i),
    ).toBeInTheDocument();
  });

  it("puts a failed person's error in the panel instead of an empty pick list", async () => {
    renderTab(
      run({
        users: [
          user({
            slug: "mike",
            display_name: "Mike",
            status: "error",
            error: "TMDB 401 Unauthorized",
            breakdown: [],
          }),
        ],
      }),
    );

    const alert = screen.getByRole("alert");
    expect(
      within(alert).getByText(/TMDB 401 Unauthorized/),
    ).toBeInTheDocument();
  });

  it("says so when a run built no rows at all", () => {
    renderTab(run({ users: [], shared_rows: [] }));

    expect(screen.getByText("This run built no rows")).toBeInTheDocument();
  });
});

describe("RunRowsTab — a run that is still going", () => {
  it("says it is working, not that the run is too old to show rows", () => {
    // A running run has nothing persisted yet, so it lands in the empty state — which used to blame
    // a legacy run for a run that had started seconds earlier.
    renderTab(
      run({
        users: [],
        shared_rows: [],
        finished_at: null,
      } as unknown as Partial<RunDetail>),
    );

    expect(screen.getByText(/Getting ready/i)).toBeInTheDocument();
    // The old copy pointed at a People tab that no longer exists.
    expect(screen.queryByText(/People tab/i)).not.toBeInTheDocument();
    expect(
      screen.queryByText(/before this view existed/i),
    ).not.toBeInTheDocument();
  });

  it("says a run that failed at the start stopped, not that it is too old to show rows", () => {
    // Issue #139: Plex was unreachable, so the run errored before it knew which rows it would build
    // — and the page blamed a legacy run for one that had been started a minute earlier.
    renderTab(
      run({
        users: [],
        shared_rows: [],
        status: "error",
        error:
          "Shortlist could not reach Plex at http://pms:32400: it did not answer in time.",
      } as unknown as Partial<RunDetail>),
    );

    expect(
      screen.getByText("This run stopped before it built any rows"),
    ).toBeInTheDocument();
    expect(screen.getByText(/The error above says why/)).toBeInTheDocument();
    expect(
      screen.queryByText(/before this view existed/i),
    ).not.toBeInTheDocument();
  });
});

describe("RunRowsTab — a run stopped before anyone's turn", () => {
  // `aborted` covers a cancel and a restart alike, so the page blames neither.
  it("says it was stopped, not that it is too old to show rows", () => {
    // Live run 77: a dry run cancelled before its first person. It has no error and no rows, so it
    // fell through to the copy meant for runs that predate this view, on the day it was made.
    renderTab(
      run({
        status: "aborted",
        dry_run: true,
        shared_rows: [],
        users: [
          user({
            status: "skipped",
            reason: "The run was cancelled before this person's turn.",
            rows_considered: {},
          }),
        ],
      } as unknown as Partial<RunDetail>),
    );

    expect(
      screen.getByText("This run was stopped before it built any rows"),
    ).toBeInTheDocument();
    expect(
      screen.queryByText(/before this view existed/i),
    ).not.toBeInTheDocument();
  });
});

describe("RunRowsTab — per-row cost", () => {
  const rowBreakdown = () => [
    {
      row_slug: "picked",
      row_title: "✨ Picked for You",
      library_key: "1",
      library_title: "Movies",
      added: [],
      removed: [],
      kept: [],
      deleted: [],
      created: false,
      picks: [],
    },
    {
      row_slug: "because",
      row_title: "🎯 Because you watched",
      library_key: "1",
      library_title: "Movies",
      added: [],
      removed: [],
      kept: [],
      deleted: [],
      created: false,
      picks: [],
    },
  ];

  const PERSON_WHOLE_RUN_MS = 442000; // "7m 22s" — must never appear on this row's panel

  /** Two rows sharing one gather/curate pool — the shape `RunUserOut.cost` sends. */
  const runWithPerRowCost = run({
    users: [
      user({
        duration_ms: PERSON_WHOLE_RUN_MS,
        rows_considered: { picked: "due", because: "due" },
        breakdown: rowBreakdown(),
        has_trace: false,
        cost: {
          setup_ms: 421000,
          rows: {
            picked: { duration_ms: 72300, blocked_ms: 300 },
            because: { duration_ms: 9120, blocked_ms: 880 },
          },
          pools: [
            {
              label: "movie · tmdb, llm_web",
              tokens: 15917,
              exa_searches: 3,
              duration_ms: 398000,
              rows: ["picked", "because"],
            },
          ],
        },
      }),
    ],
  });

  /** Two shared pools with DIFFERENT row counts — the shape a server with both a Movies and a TV
   *  Shows library produces. Naming only the first pool's row count here would misstate the second. */
  const runWithTwoSharedPools = run({
    users: [
      user({
        duration_ms: PERSON_WHOLE_RUN_MS,
        rows_considered: { picked: "due", because: "due" },
        breakdown: rowBreakdown(),
        has_trace: false,
        cost: {
          setup_ms: 421000,
          rows: {
            picked: { duration_ms: 72300, blocked_ms: 300 },
            because: { duration_ms: 9120, blocked_ms: 880 },
          },
          pools: [
            {
              label: "movie · tmdb, llm_web",
              tokens: 15917,
              exa_searches: 3,
              duration_ms: 398000,
              rows: ["picked", "because"],
            },
            {
              label: "show · tmdb, llm_web",
              tokens: 4200,
              exa_searches: 1,
              duration_ms: 23000,
              rows: ["picked", "popular"],
            },
          ],
        },
      }),
    ],
  });

  const legacyRun = run({
    users: [
      user({
        duration_ms: PERSON_WHOLE_RUN_MS,
        rows_considered: { picked: "due", because: "due" },
        breakdown: rowBreakdown(),
        has_trace: false,
        cost: null,
      }),
    ],
  });

  /** A row whose every candidate source was down: `pools_for` returns `None`, the row loop
   *  `continue`s in microseconds, and `_row_timer` still stamps it — with both `duration_s` and
   *  `blocked_s` rounded down to exactly 0. */
  const runWithZeroCostRow = run({
    users: [
      user({
        duration_ms: PERSON_WHOLE_RUN_MS,
        rows_considered: { picked: "due", because: "due" },
        breakdown: rowBreakdown(),
        has_trace: false,
        cost: {
          setup_ms: 421000,
          rows: {
            picked: { duration_ms: 0, blocked_ms: 0 },
            because: { duration_ms: 9120, blocked_ms: 880 },
          },
          pools: [],
        },
      }),
    ],
  });

  /** One shared pool ("picked"/"because" draw from it) plus one SOLO pool for a third row that
   *  overrode its own sources ("solo" — its own `pool_key`, so it can never land in the shared one).
   *  The token figure sums both; the annotation must not credit the shared pool with the solo pool's
   *  spend just because it happens to be the only OTHER pool this person has. */
  const runWithMixedSharedAndSoloPools = run({
    users: [
      user({
        duration_ms: PERSON_WHOLE_RUN_MS,
        rows_considered: { picked: "due", because: "due", solo: "due" },
        breakdown: [
          ...rowBreakdown(),
          {
            row_slug: "solo",
            row_title: "🍿 Solo Pick",
            library_key: "1",
            library_title: "Movies",
            added: [],
            removed: [],
            kept: [],
            deleted: [],
            created: false,
            picks: [],
          },
        ],
        has_trace: false,
        cost: {
          setup_ms: 421000,
          rows: {
            picked: { duration_ms: 72300, blocked_ms: 300 },
            because: { duration_ms: 9120, blocked_ms: 880 },
            solo: { duration_ms: 5000, blocked_ms: 0 },
          },
          pools: [
            {
              label: "movie · tmdb_similar",
              tokens: 15917,
              exa_searches: 3,
              duration_ms: 398000,
              rows: ["picked", "because"],
            },
            {
              label: "movie · tmdb_discover",
              tokens: 500,
              exa_searches: 0,
              duration_ms: 4000,
              rows: ["solo"],
            },
          ],
        },
      }),
    ],
  });

  it("shows this row's own time, not the person's whole-run total", async () => {
    render(
      <RunRowsTab run={runWithPerRowCost} titles={{}} idBySlug={new Map()} />,
    );
    await userEvent.click(
      screen.getByRole("button", { name: /Picked for You/ }),
    );
    // Row-scoped in both places it appears — the panel header and the person list beside it (see
    // the next test) — so "12s" now legitimately shows up twice; the point is that the person's
    // whole-run total ("7m 22s") shows up nowhere.
    expect(screen.getAllByText(/12s/).length).toBeGreaterThan(0);
    expect(screen.queryByText(/7m 22s/)).not.toBeInTheDocument();
  });

  it("shows a different row-scoped time for the same person under each row", async () => {
    // The regression that started all of this: two rows for the same person read as costing the
    // same amount, because both showed the person's one whole-run duration. The person list next to
    // the panel is the exact spot the original bug report pointed at ("the people names have the
    // same processing time"), so it has to earn its own row-scoped number too, not just the header.
    render(
      <RunRowsTab run={runWithPerRowCost} titles={{}} idBySlug={new Map()} />,
    );
    const pickedToggle = screen.getByRole("button", { name: /Picked for You/ });

    await userEvent.click(pickedToggle);
    expect(screen.getByRole("tab")).toHaveTextContent("1m 12s");

    await userEvent.click(pickedToggle); // collapse before opening the other row
    await userEvent.click(
      screen.getByRole("button", { name: /Because you watched/ }),
    );
    expect(screen.getByRole("tab")).toHaveTextContent("8.2s");
  });

  it("attributes AI tokens to the shared setup, naming both rows that used the pool", async () => {
    render(
      <RunRowsTab run={runWithPerRowCost} titles={{}} idBySlug={new Map()} />,
    );
    await userEvent.click(
      screen.getByRole("button", { name: /Picked for You/ }),
    );
    // "shared setup" moved into the line's `title` with the rest of the breakdown (audit finding,
    // Sep 2026: it and "waiting" are engineer concepts). The TOKENS stay on screen — those are
    // money, not internals — which is what this test is actually about.
    expect(screen.getByText(/15,917/)).toBeInTheDocument();
    expect(
      screen.getByTitle(/setup was shared across everyone in this run/i),
    ).toBeInTheDocument();
  });

  it("says how many pools were shared, not 'one pool', when more than one contributed", async () => {
    // The bug this guards: the panel used to find only the FIRST pool with more than one row and
    // report that pool's row count, so a server with two shared pools of different sizes (Movies and
    // TV Shows, here 2 rows and 2 rows but drawn from different row sets) read as "one pool" — wrong
    // about the second pool whenever its count differs from the first.
    render(
      <RunRowsTab
        run={runWithTwoSharedPools}
        titles={{}}
        idBySlug={new Map()}
      />,
    );
    await userEvent.click(
      screen.getByRole("button", { name: /Picked for You/ }),
    );
    expect(screen.getByText(/shared across 2 pools/i)).toBeInTheDocument();
    expect(screen.queryByText(/one pool, shared by/i)).not.toBeInTheDocument();
    // Both pools' tokens are still summed into the one figure shown.
    expect(screen.getByText(/20,117/)).toBeInTheDocument();
  });

  it("shows the shared setup's web-search count beside its tokens", async () => {
    render(
      <RunRowsTab run={runWithPerRowCost} titles={{}} idBySlug={new Map()} />,
    );
    await userEvent.click(
      screen.getByRole("button", { name: /Picked for You/ }),
    );
    // The old whole-person header called `webSearchSummary(result.exa_searches)`; the row-scoped
    // panel dropped it with no replacement, so a run's Exa spend became visible only on the People
    // tab. It belongs beside the tokens on the shared-setup line — Exa searches happen during the
    // candidate gather, which is shared setup, same as the tokens.
    expect(screen.getByText(/3 web searches/i)).toBeInTheDocument();
  });

  it("does not credit a shared pool with a solo pool's tokens when a row overrides its sources", async () => {
    // The bug this guards: the annotation counted only pools with more than one row, but the token
    // figure it sits beside is summed over EVERY pool — so a person with one shared pool plus a row
    // that overrides its sources (and so gets its own single-row pool) read as "one pool, shared by
    // 2 rows" for a total that included tokens the shared pool never spent.
    render(
      <RunRowsTab
        run={runWithMixedSharedAndSoloPools}
        titles={{}}
        idBySlug={new Map()}
      />,
    );
    await userEvent.click(
      screen.getByRole("button", { name: /Picked for You/ }),
    );
    // The total is still the honest sum of both pools (15,917 + 500).
    expect(screen.getByText(/16,417/)).toBeInTheDocument();
    // But the claim beside it must be scoped to what's actually shared — not "shared by N rows" for
    // a total that includes a pool only one row ever drew from.
    expect(screen.getByText(/1 of 2 pools shared/i)).toBeInTheDocument();
    expect(screen.queryByText(/shared by \d+ rows?/i)).not.toBeInTheDocument();
  });

  /** A shared pool that ran (two rows drew from it) but spent no AI tokens and made no web
   *  searches — a row whose sources returned cached/library-only candidates, so gather never called
   *  the LLM or Exa. */
  const runWithZeroTokenSharedPool = run({
    users: [
      user({
        duration_ms: PERSON_WHOLE_RUN_MS,
        rows_considered: { picked: "due", because: "due" },
        breakdown: rowBreakdown(),
        has_trace: false,
        cost: {
          setup_ms: 283,
          rows: {
            picked: { duration_ms: 30, blocked_ms: 12 },
            because: { duration_ms: 9120, blocked_ms: 880 },
          },
          pools: [
            {
              label: "movie · tmdb_similar",
              tokens: 0,
              exa_searches: 0,
              duration_ms: 283,
              rows: ["picked", "because"],
            },
          ],
        },
      }),
    ],
  });

  it("hides the AI-token clause and its pool note when the shared pool spent nothing", async () => {
    // The bug: `setup.pools.length > 0` gated the clause, not whether the summed tokens were
    // nonzero — so a pool that ran but spent 0 tokens still printed "0 AI tokens (one pool, shared
    // by 2 rows)", noise with nothing to attribute. The web-search clause must degrade the same way.
    render(
      <RunRowsTab
        run={runWithZeroTokenSharedPool}
        titles={{}}
        idBySlug={new Map()}
      />,
    );
    await userEvent.click(
      screen.getByRole("button", { name: /Picked for You/ }),
    );
    // The TOTAL is what shows now, with the split behind it: "25ms · 8ms waiting · shared setup
    // 159ms" put two engineer concepts on screen, neither of them something the owner acts on
    // (audit finding, Sep 2026). 30ms total = 18ms working + 12ms waiting.
    expect(screen.getAllByText(/30ms/).length).toBeGreaterThan(0);
    expect(screen.queryByText(/12ms waiting/)).not.toBeInTheDocument();
    expect(screen.queryByText(/shared setup 283ms/)).not.toBeInTheDocument();
    const timing = screen.getByTitle(/for this row:/i);
    expect(timing.getAttribute("title")).toContain(
      "18ms working, 12ms waiting for the Plex write lock",
    );
    expect(timing.getAttribute("title")).toContain("a further 283ms of setup");
    // No AI-token clause, and no pool parenthetical.
    expect(screen.queryByText(/AI tokens/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/shared by \d+ rows?/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/pools shared/i)).not.toBeInTheDocument();
    // No web-search clause either.
    expect(screen.queryByText(/web search/i)).not.toBeInTheDocument();
  });

  it("does not show a waiting clause for a row that did no work (0ms · 0ms)", async () => {
    // A row whose every candidate source is down `continue`s in microseconds, so `duration_ms` and
    // `blocked_ms` both truncate to 0 — and the old guard (`blocked_ms >= duration_ms * 0.1`) reads
    // TRUE when both are 0, printing "0ms waiting" for a row that never waited on anything.
    render(
      <RunRowsTab run={runWithZeroCostRow} titles={{}} idBySlug={new Map()} />,
    );
    await userEvent.click(
      screen.getByRole("button", { name: /Picked for You/ }),
    );
    expect(screen.queryByText(/waiting/i)).not.toBeInTheDocument();
    // And not in the breakdown behind it either — moving the clause into a `title` must not be a
    // way for the 0ms-waiting claim to come back where nobody looks.
    expect(screen.queryByTitle(/waiting for the Plex write lock/i)).toBeNull();
  });

  /** A run cancelled part-way through this person: "picked" was written, "because" never was —
   *  but `_row_timer` wraps the loop body and starts BEFORE the cancel check, so a cost exists for
   *  it anyway. That cost is what the person list used to render, as a green tick beside "0s". */
  const cancelledMidPerson = run({
    status: "aborted",
    users: [
      user({
        duration_ms: PERSON_WHOLE_RUN_MS,
        rows_considered: { picked: "due", because: "due" },
        breakdown: rowBreakdown().slice(0, 1),
        has_trace: false,
        cost: {
          setup_ms: 421000,
          rows: {
            picked: { duration_ms: 72300, blocked_ms: 300 },
            because: { duration_ms: 0, blocked_ms: 0 },
          },
          pools: [],
        },
      }),
    ],
  });

  it("says a row that was never written was not built, rather than ticking it off in 0s", async () => {
    render(
      <RunRowsTab
        run={cancelledMidPerson}
        titles={CONFIG_NAMES}
        idBySlug={new Map()}
      />,
    );
    await userEvent.click(
      screen.getByRole("button", { name: /Because you watched/ }),
    );

    const person = screen.getByRole("tab", { name: /Sarah/ });
    expect(within(person).getByText(/not built/i)).toBeInTheDocument();
    // The whole point: no duration and no success tick on a row nothing was written for.
    expect(within(person).queryByText(/^0s$/)).not.toBeInTheDocument();
  });

  it("says not built when the person's ONLY row is the one that was skipped", async () => {
    // The case the first version of this got wrong: it discriminated legacy-run from not-built on
    // whether the breakdown was empty, and a person whose only row was skipped has an empty
    // breakdown too — so exactly the person this exists to catch still got a tick. What actually
    // separates the two is whether per-row COST was recorded at all.
    const onlyRowSkipped = run({
      status: "aborted",
      users: [
        user({
          duration_ms: PERSON_WHOLE_RUN_MS,
          rows_considered: { picked: "due" },
          breakdown: [],
          has_trace: false,
          cost: {
            setup_ms: 421000,
            rows: { picked: { duration_ms: 0, blocked_ms: 0 } },
            pools: [],
          },
        }),
      ],
    });

    // No click: with a single row in the run the card starts open (`defaultOpen={groups.length === 1}`).
    render(
      <RunRowsTab
        run={onlyRowSkipped}
        titles={CONFIG_NAMES}
        idBySlug={new Map()}
      />,
    );

    const person = await screen.findByRole("tab", { name: /Sarah/ });
    expect(within(person).getByText(/not built/i)).toBeInTheDocument();
  });

  it("still ticks off the row the same cancelled run DID write", async () => {
    // The other half — a cancel must not repaint the work that already happened as not-done. Same
    // person, same run, the row above the one it stopped on.
    render(
      <RunRowsTab
        run={cancelledMidPerson}
        titles={CONFIG_NAMES}
        idBySlug={new Map()}
      />,
    );
    await userEvent.click(
      screen.getByRole("button", { name: /Picked for You/ }),
    );

    const person = screen.getAllByRole("tab", { name: /Sarah/ })[0];
    expect(within(person!).getByText(/1m 12s/)).toBeInTheDocument();
    expect(within(person!).queryByText(/not built/i)).not.toBeInTheDocument();
  });

  it("says timing was not recorded for a legacy run instead of showing 0s", async () => {
    render(<RunRowsTab run={legacyRun} titles={{}} idBySlug={new Map()} />);
    await userEvent.click(
      screen.getByRole("button", { name: /Picked for You/ }),
    );
    expect(screen.getByText(/not recorded/i)).toBeInTheDocument();
    expect(screen.queryByText(/^0s$/)).not.toBeInTheDocument();
  });
});

describe("RunRowsTab — a shared row that hasn't built yet", () => {
  it("says it is pending and explains why, instead of an empty box", async () => {
    // A shared row builds LAST, after every person, so this is the state it sits in for most of a
    // run. The panel returned nothing, which read as broken rather than as not-started.
    renderTab(
      run({
        users: [],
        shared_rows: [],
        finished_at: null,
        stats: {
          expected_rows: [
            {
              slug: "popular",
              title: CONFIG_NAMES.popular,
              build: "shared",
            },
          ],
        },
      } as unknown as Partial<RunDetail>),
    );

    expect(screen.getByText("👥 Popular on Home Server")).toBeInTheDocument();
    expect(screen.getByText("Waiting")).toBeInTheDocument();

    // Sole row, so it is already open — the panel must explain itself rather than be an empty box.
    expect(
      screen.getByText(/builds after everyone’s own rows/i),
    ).toBeInTheDocument();
  });

  it("shows a per-person row's name with readable words, not a placeholder chip", () => {
    const { container } = renderTab(
      run({
        users: [
          user({
            rows_considered: { picked: "not_due", because: "due" },
            breakdown: [{ row_slug: "because", row_title: "x", library_key: "1", library_title: "Movies", added: [], removed: [], kept: [], deleted: [], created: false, picks: [] }],
          }),
        ],
      }),
    );
    expect(container).toHaveTextContent("Because you watched each person’s top title");
    expect(container).not.toHaveTextContent("top seed");
  });

  it("shows each per-person row's status while it is still closed", () => {
    const delivered = (row_slug: string) => ({ row_slug, row_title: "x", library_key: "1", library_title: "Movies", added: [], removed: [], kept: [], deleted: [], created: false, picks: [] });
    renderTab(
      run({
        users: [user({ rows_considered: { picked: "due", because: "due" }, breakdown: [delivered("picked"), delivered("because")] })],
      }),
    );
    // With two rows neither card opens by itself, so the only badges on screen are the headers' own.
    const headers = screen.getAllByRole("button", { expanded: false });
    expect(headers).toHaveLength(2);
    expect(screen.getAllByText("OK")).toHaveLength(2);
    // A per-person trace belongs to the person, so no row header links to one.
    expect(screen.queryByRole("link", { name: /Trace/ })).toBeNull();
  });

  it("says on a closed row header how many people it failed for", () => {
    renderTab(
      run({
        users: [
          user({ status: "error", error: "Write failed", rows_considered: { picked: "due", because: "due" }, breakdown: [] }),
        ],
      }),
    );
    const headers = screen.getAllByRole("button", { expanded: false });
    expect(headers).toHaveLength(2);
    for (const header of headers) {
      // The badge sits beside the header button, in the same strip.
      expect(within(header.parentElement!).getByText("1 failed")).toBeInTheDocument();
    }
  });
});
