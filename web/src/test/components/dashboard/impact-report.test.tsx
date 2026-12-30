import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ImpactReport } from "@/components/dashboard/impact-report";
import { bucketLabel } from "@/lib/format";
import type * as ApiModule from "@/lib/api";
import type { api } from "@/lib/api";
import { deletedRow, recentWatch, reportPerson, reportRow } from "@/test/support/report-builders";
import { queryKeys } from "@/lib/queries";
import { clearCachedReports } from "@/lib/report-cache";
import type { EffectivenessReport, ReportWindow } from "@/lib/types";
import { longDateTime } from "@/lib/when";

const { getReport, syncWatched, getDeletedRows, clearDeletedRows, getSchedule } = vi.hoisted(() => ({
  getReport: vi.fn<typeof api.getReport>(),
  syncWatched: vi.fn<typeof api.syncWatched>(),
  getDeletedRows: vi.fn<typeof api.getDeletedRows>(),
  clearDeletedRows: vi.fn<typeof api.clearDeletedRows>(),
  getSchedule: vi.fn<typeof api.getSchedule>(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      getReport: (window: ReportWindow) => getReport(window),
      syncWatched: () => syncWatched(),
      getDeletedRows: () => getDeletedRows(),
      getSchedule: () => getSchedule(),
      clearDeletedRows: (slug?: string) => clearDeletedRows(slug),
    },
  };
});

function renderReport(client = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ImpactReport />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const LANDING = {
  delivered: 10,
  watched: 4,
  finished: 3,
  finished_rate: 0.3,
  rate: 0.4,
  cohort_from: "2026-05-30T00:00:00Z",
  cohort_to: "2026-06-29T00:00:00Z",
  matured_days: 30,
};

// Distinct from every other figure in the fixture, so a swapped slot renders as different text.
const VIEWING_SHARE = { watched: 537, from_rows: 82, rate: 0.153 };

const EMPTY = {
  window: "30" as ReportWindow,
  window_days: 30,
  ever_watched: true,
  trend_unit: "week" as const,
  since: "2026-06-29T00:00:00Z",
  first_pick: "2026-01-01T00:00:00Z",
  watch_sync: {
    last: null,
    next: null,
    live_since: new Date().toISOString(),
    live_down_since: null,
  },
  coverage: {
    users_enabled: 5,
    users_total: 6,
    users_with_picks: 4,
    // Emitted by the API, never derived here: `users_with_picks - users_watched` subtracts two
    // differently-scoped populations and can read zero while somebody watched nothing.
    users_idle: 0,
    users_watched: 3,
    users_watched_delta: 1,
    rows_enabled: 2,
  },
  runs: {
    total: 3,
    in_window: 3,
    in_window_delta: 0,
    last_finished: null,
    last_status: "ok",
    errors_last: 0,
  },
  // Every one of these DISTINCT. They were `sent: 2, pending: 1, watched_after_sent: 1`, and with two
  // of the three equal the requests line could put any figure in any slot with nothing to notice.
  // Distinct values are what make a swap show up as different text.
  requests: { sent: 21, pending: 22, watched_after_sent: 23, old_unwatched: 0 },
  top_titles: [] as EffectivenessReport["top_titles"],
};

const REPORT: EffectivenessReport = {
  overall: {
    // DISTINCT on purpose. `watched: 4` used to collide with the "4 of 10" in the landing detail
    // inside the same card, so the verdict's 4xl headline could render ANY other figure and the
    // assertion would still find a "4" somewhere.
    delivered: 100,
    watched: 41,
    watched_prev: 2,
    watched_delta: 2,
    finished: 32,
    bounced: 1,
    dropped: 2,
    median_days_to_watch: 3.5,
    landing: LANDING,
    viewing_share: VIEWING_SHARE,
  },
  ...EMPTY,
  top_titles: [
    {
      tmdb_id: 693134,
      media_type: "movie",
      title: "Dune: Part Two",
      watchers: 3,
      rating_key: 7007,
      year: 2024,
      watcher_sample: [
        { id: 42, name: "Sarah H" },
        { id: 43, name: "Mike" },
      ],
      rows: ["Popular on SFLIX"],
    },
  ],
  trend: [{ start: "2026-07-13", watched: 4, finished: 3 }],
  per_user: [
    {
      id: 42,
      username: "sarah",
      display_name: "Sarah H",
      slug: "sarah",
      enabled: true,
      // All three DISTINCT, and distinct from every per_row figure, so a wrong-field swap on the
      // person line changes the rendered text. The per_row assertions used to cover the row half
      // while the person half was asserted by nothing.
      delivered: 61,
      watched: 34,
      finished: 12,
    },
  ],
  per_row: [
    {
      slug: "picked",
      section_key: "10",
      library: "Movies",
      name: "✨ Movies Picked for You",
      deleted: false,
      delivered: 10,
      watched: 4,
      finished: 4,
    },
    {
      slug: "faves",
      section_key: "20",
      library: "TV Shows",
      name: "My Faves",
      deleted: false,
      delivered: 6,
      watched: 3,
      finished: 0,
    },
  ],
  recent: [
    {
      user_id: 42,
      username: "sarah",
      // DIFFERENT from `username`, so swapping the two is visible. They were both "sarah", which is
      // why the linked name could render the raw Plex username with nothing to catch it.
      display_name: "Sarah H",
      title: "Dune: Part Two",
      media_type: "movie",
      tmdb_id: 693134,
      rating_key: 7007,
      year: 2024,
      row: "✨ Movies Picked for You",
      library: "Movies",
      seed_title: "Arrival",
      // DISTINCT times. Both were `new Date()`, so the feed could print the finish time where the
      // watch time belongs and read identically.
      watched_at: new Date(Date.now() - 5 * 3600_000).toISOString(),
      finished_at: new Date(Date.now() - 1 * 3600_000).toISOString(),
    },
  ],
};

beforeEach(() => {
  getReport.mockReset().mockResolvedValue(REPORT);
  getSchedule.mockReset().mockRejectedValue(new Error("no schedule"));
  getDeletedRows.mockReset().mockResolvedValue([]);
  syncWatched.mockReset().mockResolvedValue({ started: true, job_id: 1 });
  clearDeletedRows.mockReset().mockResolvedValue({ cleared: 1, picks: 5, slugs: ["zz-claude-test"] });
});

const DELETED_ROW = reportRow({ slug: "zz-claude-test", name: "zz-claude-test", deleted: true, delivered: 5 });

describe("ImpactReport", () => {

  it("shows the headline metrics, breakdowns, requests, and recent-watches feed", async () => {
    renderReport();

    expect(await screen.findByTestId("verdict-watched")).toBeTruthy();
    expect(screen.getByText("People watching from rows")).toBeTruthy();
    expect(screen.getByTestId("verdict-reach")).toHaveTextContent("3 of 5");
    // Each requests figure in its OWN slot: the three are distinct in the fixture, and the line names each.
    const requests = screen.getByRole("region", { name: "Requests" });
    expect(screen.getByTestId("requests-sent")).toHaveTextContent(/^21$/);
    expect(requests).toHaveTextContent("21 sent, 23 watched since");
    expect(requests).toHaveTextContent("22 awaiting approval");
    expect(within(requests).getByRole("link", { name: /Review/ })).toHaveAttribute("href", "/requests");
    // One link: the Sent tab is one click further, on that page.
    expect(within(requests).getAllByRole("link")).toHaveLength(1);
    // The DISPLAY name, which is what the UI is supposed to render — `username` is "sarah".
    expect(screen.getAllByText("Sarah H").length).toBeGreaterThan(0);
    expect(screen.queryByText("sarah")).toBeNull();
    // The feed times the WATCH, not the finish — a series finished weeks after it was started would
    // otherwise read as just watched.
    // How long ago, at a glance. The hover gives the full date, which a bare clock time cannot.
    const watch = REPORT.recent[0]!;
    const when = screen.getByText("5h ago");
    expect(when).toHaveAttribute("title", longDateTime(watch.watched_at!));
    expect(when.getAttribute("title")).toContain(String(new Date(watch.watched_at!).getFullYear()));
    expect(screen.queryByText("1h ago")).toBeNull();
    // Delivered counts are the figures panel's alone; a person's line says what they watched.
    expect(screen.getByTestId("who-is-watching")).not.toHaveTextContent("delivered");
    // The PERSON line's own figures. Only the per_row lines were ever asserted, so ByPerson could
    // put another count in the watched slot with nothing to notice.
    expect(document.body.textContent).toMatch(/34\s*watched, 12\s*finished/);
    expect(screen.queryByText(/3 of 6/)).toBeNull();
    expect(screen.getAllByText("Dune: Part Two").length).toBeGreaterThan(0); // top titles + recent
    await userEvent.click(screen.getByRole("button", { name: "By row" }));
    // By row is split per library: a {library_name} row reads its library in the name; a plain-named
    // row ("My Faves") names its library beside it.
    expect(
      screen.getAllByText("✨ Movies Picked for You").length,
    ).toBeGreaterThan(0);
    expect(screen.getByText("My Faves")).toBeTruthy();
    expect(screen.getByText("TV Shows")).toBeTruthy(); // the library beside the plain-named row
  });

  it("remembers By row across a remount", async () => {
    const first = renderReport();
    await userEvent.click(await screen.findByRole("button", { name: "By row" }));
    expect(localStorage.getItem("shortlist.dashboard.whoWatching")).toBe("row");
    first.unmount();

    renderReport();
    expect(await screen.findByRole("button", { name: "By row" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "By person" })).toHaveAttribute("aria-pressed", "false");
  });

  it("falls back to By person when the stored choice is unknown", async () => {
    localStorage.setItem("shortlist.dashboard.whoWatching", "bogus");
    renderReport();
    expect(await screen.findByRole("button", { name: "By person" })).toHaveAttribute("aria-pressed", "true");
  });

  it("collapses to one 'What happens next' card the morning after the first run", async () => {
    // Rows delivered, nothing watched in any window: six half-empty panels would say "nothing" six times.
    getReport.mockResolvedValue({
      ...REPORT,
      overall: { ...REPORT.overall, watched: 0, finished: 0, dropped: 0, bounced: 0, median_days_to_watch: null },
      ever_watched: false,
      trend: REPORT.trend.map((bar) => ({ ...bar, watched: 0, finished: 0 })),
      recent: [],
    });
    renderReport();

    expect(await screen.findByText(/Nothing watched yet/)).toBeTruthy();
    expect(screen.getByRole("heading", { name: "What happens next" })).toBeTruthy();
    expect(screen.getByText(/Review/)).toHaveAttribute("href", "/requests");
    expect(screen.queryByRole("heading", { name: "Who’s watching" })).toBeNull();
    expect(screen.queryByTestId("verdict-watched")).toBeNull();
  });

  it("shows Finished beside Watched, never instead of it", async () => {
    // A series is credited as watched on its FIRST episode, so a lone watched count says nothing
    // about whether anyone saw a thing out. Both numbers have to be on the page for that to read.
    renderReport();

    const card = await screen.findByTestId("verdict");
    // Read through the TEST IDS, not by hunting the card's text. `toContain("4")` is satisfied by
    // the "4 of 10" in the landing detail inside this same card, so the 4xl headline — the biggest
    // number on the dashboard — could render ANY other figure in the payload and it would still pass.
    // The ids exist precisely so the two figures can be named.
    expect(screen.getByTestId("verdict-watched").textContent).toBe("41");
    expect(screen.getByTestId("verdict-finished").textContent).toBe("32");
    // And both inside the SAME card, so the verdict still has to read as one sentence.
    expect(card).toContainElement(screen.getByTestId("verdict-watched"));
    expect(card).toContainElement(screen.getByTestId("verdict-finished"));
    expect(card.textContent).toMatch(/Finished\s*32/);
    // NO "N picks delivered". `watched` is windowed on when the watch happened and `delivered` on
    // when the pick was created, so the ratio that sentence invited was never a rate of anything —
    // and the correctly matched cohort is already rendered below it.
    expect(card.textContent).not.toMatch(/picks delivered/);
  });

  it("qualifies each person and row line with what was actually finished", async () => {
    // The line that makes the difference visible: the TV row landed 3 and finished none of them,
    // while the movie row finished all 4 it landed. Before the split these rendered identically.
    // Asserted against the rendered text because the count and its word are separate elements.
    renderReport();
    await screen.findByTestId("verdict-watched");
    await userEvent.click(screen.getByRole("button", { name: "By row" }));

    const page = document.body.textContent ?? "";
    expect(page).toContain("4 watched, 4 finished");
    expect(page).toContain("3 watched, 0 finished");
  });

  it("defaults to the 30-day window and refetches when it changes", async () => {
    renderReport();
    await screen.findByTestId("verdict-watched");

    expect(getReport).toHaveBeenCalledWith("30");

    await userEvent.click(screen.getByRole("button", { name: "90 days" }));

    expect(getReport).toHaveBeenCalledWith("90");
  });

  it("says there is no earlier period rather than dangling a comparison", async () => {
    // A server too new to have a full previous window. The API sends null rather than 0 (see
    // `TestADeltaNeedsAPreviousPeriodToCompareAgainst`) precisely so this can be said out loud —
    // "vs previous 30 days" with no number reads as a comparison that failed to render.
    getReport.mockResolvedValue({
      ...REPORT,
      overall: { ...REPORT.overall, watched_prev: null, watched_delta: null },
    });
    renderReport();

    expect(await screen.findByText(/no earlier period yet/i)).toBeTruthy();
    expect(screen.queryByText(/vs previous/i)).toBeNull();
  });

  it("says whether live tracking is actually running", async () => {
    // A separate mechanism from the scheduled sync, and it fails on its own. It is the ONLY source
    // of a partial watch, so while it is down the page stops learning how far anyone gets — and
    // every other number on it carries on looking healthy.
    renderReport();

    // Healthy shows no status, only the manual sync control.
    expect(await screen.findByTestId("verdict")).toBeTruthy();
    expect(screen.queryByText(/Watch sync:/)).toBeNull();
    expect(screen.getByRole("button", { name: /sync now/i })).toBeTruthy();
  });

  it("says so, and for how long, when the listener has dropped", async () => {
    getReport.mockResolvedValue({
      ...REPORT,
      watch_sync: {
        ...REPORT.watch_sync,
        live_down_since: new Date(Date.now() - 3 * 3600_000).toISOString(),
      },
    });
    renderReport();

    // "and for how long" is in this test's NAME, and it did not check it: `/Live tracking down/` is a
    // prefix that matches whatever duration follows, so reading `live_since` instead of
    // `live_down_since` — reporting "down just now" during a three-hour outage — passed.
    expect(await screen.findByText(/live tracking down 3h ago/)).toBeTruthy();
    expect(screen.getByText(/Watch sync:/)).toBeTruthy();
  });

  it("reports a synced watch status", async () => {
    // The default fixture has `sync.last: null`, so the synced branch never rendered.
    // (The last run's outcome used to sit on this line too. It moved to the dashboard's status strip,
    // which already reported the same run — its three tiers are tested in dashboard.test.tsx.)
    getReport.mockResolvedValue({
      ...REPORT,
      watch_sync: {
        ...REPORT.watch_sync,
        last: new Date(Date.now() - 7200_000).toISOString(),
      },
    });
    renderReport();

    expect(await screen.findByTitle("Last synced 2h ago")).toBeTruthy();
    expect(screen.queryByTitle("Not synced yet")).toBeNull();
  });

  it("leaves the last run's outcome to the status strip, which already reports it", async () => {
    getReport.mockResolvedValue({
      ...REPORT,
      runs: { ...REPORT.runs, last_finished: new Date(Date.now() - 3600_000).toISOString(), errors_last: 2 },
    });
    renderReport();

    await screen.findByTestId("verdict-watched");
    expect(screen.queryByText(/Last run/)).toBeNull();
  });

  it("draws a gain as a gain and a loss as a loss", async () => {
    // The only Delta test used `value: null`, so nothing asserted how a real delta renders — the
    // sign and the colour could both invert and every test passed. +2 must read as up.
    renderReport();

    const delta = await screen.findByText(/30 days before/);
    expect(delta.textContent).toMatch(/\+2/);
    expect(delta.className).toMatch(/success/);
  });

  it("names the period a change is measured against", async () => {
    renderReport();

    const delta = await screen.findByText(/30 days before/);
    expect(delta.textContent).toBe("+2 watched on the 30 days before");
  });

  it("says how much of everyone's watching came from rows, and never the number delivered", async () => {
    renderReport();

    const card = await screen.findByTestId("verdict");
    expect(card).toHaveTextContent("15% of all titles watched");
    expect(card).not.toHaveTextContent(/delivered/);
  });

  it.each([
    ["a share too small to round up", { watched: 900, from_rows: 2, rate: 0.002 }, "Under 1% of all titles watched"],
    ["a share the server's own rounding would push up", { watched: 221, from_rows: 74, rate: 0.335 }, "33% of all titles watched"],
    ["nothing from rows", { watched: 900, from_rows: 0, rate: 0 }, "0% of all titles watched"],
  ])("words %s", async (_case, viewing_share, words) => {
    getReport.mockResolvedValue({ ...REPORT, overall: { ...REPORT.overall, viewing_share } });
    renderReport();

    const line = await screen.findByText(/of all titles watched/);
    expect(line.textContent).toBe(words);
  });

  it("leaves the share out when nobody watched anything", async () => {
    getReport.mockResolvedValue({
      ...REPORT,
      overall: { ...REPORT.overall, viewing_share: { watched: 0, from_rows: 0, rate: null } },
    });
    renderReport();

    await screen.findByTestId("verdict-watched");
    expect(screen.queryByText(/of all titles watched/)).toBeNull();
  });

  it("fades the Most watched shelf's edge while it still scrolls", async () => {
    renderReport();

    expect(await screen.findByRole("list", { name: "Most watched from your rows" })).toHaveClass("scroll-strip");
  });

  it("draws a drop as a drop", async () => {
    getReport.mockResolvedValue({
      ...REPORT,
      overall: { ...REPORT.overall, watched_prev: 50, watched_delta: -9 },
    });
    renderReport();

    const delta = await screen.findByText(/30 days before/);
    expect(delta.textContent).toMatch(/−9/);
    expect(delta.className).not.toMatch(/success/);
  });

  it("says there was no change, with no sign, when nothing changed", async () => {
    // A delta of exactly zero is neither a gain nor a decline.
    getReport.mockResolvedValue({
      ...REPORT,
      overall: { ...REPORT.overall, watched_prev: 41, watched_delta: 0 },
    });
    renderReport();

    const delta = await screen.findByText(/30 days before/);
    expect(delta).toHaveTextContent("no change on the 30 days before");
    expect(delta.textContent).not.toMatch(/[+−]/);
  });

  it("distinguishes never-started from dropped", async () => {
    // A fresh install has no listener yet, which is not a fault and must not render as one.
    getReport.mockResolvedValue({
      ...REPORT,
      watch_sync: {
        ...REPORT.watch_sync,
        live_since: null,
        live_down_since: null,
      },
    });
    renderReport();

    expect(await screen.findByText(/not started/)).toBeTruthy();
  });

  it("links a person to their own page, from both places they are named", async () => {
    // The next question a name on this page provokes is "what else did they get", and that is a page
    // that already exists. `/users/:id` takes the id, which is why the report carries one — `slug`
    // addresses nothing.
    renderReport();

    const links = await screen.findAllByRole("link", { name: "Sarah H" });
    expect(links.length).toBeGreaterThanOrEqual(2); // By person, and the recent-watches feed
    for (const link of links) {
      // `?tab=watched` — arriving from a watch figure onto their ROW list is a second click for
      // something the first click already asked. The key matches the tab's LABEL, "Watched".
      expect(link.getAttribute("href")).toBe("/users/42?tab=watched");
    }
  });

  it("names someone who has left the server without linking anywhere", async () => {
    // Their watches stay on record, so the line still renders — it just has nowhere to send you, and
    // a link to a page that 404s is worse than plain text.
    getReport.mockResolvedValue({
      ...REPORT,
      recent: [
        { ...REPORT.recent[0]!, user_id: null, display_name: "departed" },
      ],
    });
    renderReport();

    expect(await screen.findByText("departed")).toBeTruthy();
    expect(screen.queryByRole("link", { name: "departed" })).toBeNull();
  });

  it("hides deleted rows behind a disclosure, and keeps their numbers", async () => {
    getReport.mockResolvedValue({
      ...REPORT,
      per_row: [
        ...REPORT.per_row,
        DELETED_ROW,
      ],
    });
    renderReport();
    await userEvent.click(await screen.findByRole("button", { name: "By row" }));

    // Collapsed by default: a row you deleted is history, not something to scroll past.
    const toggle = await screen.findByRole("button", {
      name: /Show 1 deleted row/i,
    });
    expect(screen.queryByText("zz-claude-test")).toBeNull();

    await userEvent.click(toggle);

    expect(screen.getByText("zz-claude-test")).toBeTruthy();
    expect(screen.getByText(/still counts in the totals above/i)).toBeTruthy();
  });

  it("can delete a deleted row's history for good, and says what that costs", async () => {
    getDeletedRows.mockResolvedValue([deletedRow({ first_seen: "2026-07-01T00:00:00Z", last_seen: "2026-07-02T00:00:00Z" })]);
    getReport.mockResolvedValue({
      ...REPORT,
      per_row: [
        ...REPORT.per_row,
        DELETED_ROW,
      ],
    });
    renderReport();
    await userEvent.click(await screen.findByRole("button", { name: "By row" }));

    await userEvent.click(
      await screen.findByRole("button", { name: /Show 1 deleted row/i }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: /Delete their history/i }),
    );

    // The count is the point of the confirm: "5 picks" is what makes the totals dropping expected
    // rather than a bug the owner reports later.
    // "records", not "picks": for a SHARED row the number counts watch credits, because a shared row
    // writes no pick rows at all.
    expect(screen.getByRole("alert")).toHaveTextContent(
      /5 history records in total/,
    );
    // The three sentences around the number must use the same noun. A shared-only deleted row has no
    // picks at all, so "their picks" was literally false for it.
    expect(screen.getByRole("alert")).toHaveTextContent(
      /Their history disappears from every total that counts it/,
    );
    // Clearing is never windowed, so the all-time total can exceed the lines above. Unexplained, that
    // difference reads as a bug — on the real server it was "20 picks" over a visible 5 + 5 + 5.
    expect(screen.getByRole("alert")).toHaveTextContent(
      /lines above show only the last 30 days/i,
    );
    expect(screen.getByRole("alert")).toHaveTextContent(/can.t be undone/i);
    // The warning has to name the other places these picks are counted, not just this page.
    expect(screen.getByRole("alert")).toHaveTextContent(/each person.s page/i);

    await userEvent.click(
      screen.getByRole("button", { name: /Delete the history/i }),
    );

    // No slug: the server recomputes which rows are gone, so a stale list can't purge a live row.
    expect(clearDeletedRows).toHaveBeenCalledWith(undefined);
  });

  it("says the history could not be deleted, keeps the confirm open, and forgets it on Keep it", async () => {
    getDeletedRows.mockResolvedValue([deletedRow()]);
    getReport.mockResolvedValue({
      ...REPORT,
      per_row: [
        ...REPORT.per_row,
        DELETED_ROW,
      ],
    });
    clearDeletedRows.mockRejectedValueOnce(new Error("boom"));
    renderReport();
    await userEvent.click(await screen.findByRole("button", { name: "By row" }));
    await userEvent.click(
      await screen.findByRole("button", { name: /Show 1 deleted row/i }),
    );
    await userEvent.click(screen.getByRole("button", { name: /Delete their history/i }));

    await userEvent.click(screen.getByRole("button", { name: /Delete the history/i }));

    expect(await screen.findByText("Couldn’t delete the history. Try again.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Delete the history/i })).toBeEnabled();

    // A fresh confirm must not open with the last attempt's failure already on it.
    await userEvent.click(screen.getByRole("button", { name: /Keep it/i }));
    await userEvent.click(screen.getByRole("button", { name: /Delete their history/i }));

    expect(screen.queryByText("Couldn’t delete the history. Try again.")).toBeNull();
  });

  it("deletes nothing when the confirm is dismissed", async () => {
    getDeletedRows.mockResolvedValue([deletedRow()]);
    getReport.mockResolvedValue({
      ...REPORT,
      per_row: [
        ...REPORT.per_row,
        DELETED_ROW,
      ],
    });
    renderReport();
    await userEvent.click(await screen.findByRole("button", { name: "By row" }));

    await userEvent.click(
      await screen.findByRole("button", { name: /Show 1 deleted row/i }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: /Delete their history/i }),
    );
    await userEvent.click(screen.getByRole("button", { name: /Keep it/i }));

    expect(clearDeletedRows).not.toHaveBeenCalled();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it.each([
    [[{ start: "2026-01-12", watched: 9, finished: 0 }], "9", "watched in the week of"],
    [
      [
        { start: "2026-01-12", watched: 9, finished: 0 },
        { start: "2026-07-13", watched: 2, finished: 0 },
      ],
      "11",
      "watched since the week of",
    ],
  ])("names the weeks a short trend covers, never 'this week'", async (trend, total, words) => {
    getReport.mockResolvedValue({ ...REPORT, trend });
    renderReport();

    const label = await screen.findByText(`${words} ${bucketLabel("2026-01-12", "week")}`);
    expect(label.previousElementSibling).toHaveTextContent(total);
    expect(screen.queryByText(/this week/i)).toBeNull();
  });

  async function openClearConfirm() {
    await userEvent.click(await screen.findByRole("button", { name: "By row" }));
    await userEvent.click(await screen.findByRole("button", { name: /Show 1 deleted row/i }));
    await userEvent.click(screen.getByRole("button", { name: /Delete their history/i }));
  }

  it("names every row the clear will erase, including those outside the window", async () => {
    getDeletedRows.mockResolvedValue([deletedRow(), deletedRow({ slug: "old-test-row", picks: 1 })]);
    getReport.mockResolvedValue({ ...REPORT, per_row: [...REPORT.per_row, DELETED_ROW] });
    renderReport();

    await openClearConfirm();

    const confirm = screen.getByRole("alert");
    expect(await within(confirm).findByText("old-test-row: 1 history record")).toBeInTheDocument();
    expect(within(confirm).getByText("zz-claude-test: 5 history records")).toBeInTheDocument();
    expect(confirm).toHaveTextContent("Permanently delete the history of these deleted rows?");
    expect(confirm).toHaveTextContent("6 history records in total");
  });

  it("counts a deleted row once however many libraries it covered", async () => {
    getReport.mockResolvedValue({
      ...REPORT,
      per_row: [...REPORT.per_row, DELETED_ROW, { ...DELETED_ROW, section_key: "2", library: "TV Shows" }],
    });
    renderReport();
    await userEvent.click(await screen.findByRole("button", { name: "By row" }));

    expect(await screen.findByRole("button", { name: "Show 1 deleted row" })).toBeInTheDocument();
  });

  it("holds the delete until the list of what will be erased has loaded, and offers a retry", async () => {
    getDeletedRows.mockRejectedValueOnce(new Error("boom")).mockResolvedValue([deletedRow()]);
    getReport.mockResolvedValue({ ...REPORT, per_row: [...REPORT.per_row, DELETED_ROW] });
    renderReport();

    await openClearConfirm();

    await screen.findByText("Couldn’t list what would be deleted. Try again.");
    expect(screen.getByRole("button", { name: "Delete the history" })).toBeDisabled();

    await userEvent.click(screen.getByRole("button", { name: "Try again" }));

    await screen.findByText("zz-claude-test: 5 history records");
    expect(screen.getByRole("button", { name: "Delete the history" })).toBeEnabled();
  });

  const QUIET: EffectivenessReport = {
    ...REPORT,
    ever_watched: false,
    overall: { ...REPORT.overall, watched: 0, finished: 0, dropped: 0, bounced: 0, median_days_to_watch: null },
    requests: { sent: 0, pending: 0, watched_after_sent: 0, old_unwatched: 0 },
    trend: [],
    recent: [],
  };

  it("says no row has a schedule once the schedule has loaded without one", async () => {
    getSchedule.mockResolvedValue({ jobs: [], rows: [] });
    getReport.mockResolvedValue(QUIET);
    renderReport();

    expect(
      await screen.findByText("No row has a schedule yet, so rows build only when you run them."),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Rows/ })).toHaveAttribute("href", "/rows");
  });

  it("leaves out 'What happens next' when it has nothing it can say", async () => {
    getReport.mockResolvedValue(QUIET);
    renderReport();

    expect(await screen.findByText(/Nothing watched yet/)).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "What happens next" })).toBeNull();
  });

  it("reads out a week's count on hover, and names the latest one before you hover anything", async () => {
    // The count used to hang off a native `title` on the BAR, so a quiet week's target was a ~3px
    // sliver at the bottom of an 80px box and most of the column hit nothing at all.
    getReport.mockResolvedValue({
      ...REPORT,
      trend: [
        { start: "2026-07-06", watched: 9, finished: 4 },
        { start: "2026-07-13", watched: 2, finished: 0 },
        { start: "2026-08-10", watched: 5, finished: 5 },
      ],
    });
    renderReport();

    // Nothing hovered: the readout names the LATEST week, so a touch screen — which has no hover to
    // give — still gets a number rather than a blank line.
    const readout = await screen.findByText(/watched in the week of/i);
    expect(readout).toHaveTextContent(/5/);
    // One sentence with commas: no "·" to orphan at 320px, and no "latest" tag.
    expect(readout.parentElement?.textContent).toMatch(/^5watched in the week of [^,]+, 5 finished$/);

    // The whole column is the target, including the empty space above a two-watch bar.
    const columns = screen.getAllByTestId("trend-bar");
    expect(columns).toHaveLength(3);
    await userEvent.hover(columns[1] as HTMLElement);
    expect(readout).toHaveTextContent(/2/);
    expect(readout).toHaveTextContent(/Jul/);
    expect(readout.parentElement?.textContent).toMatch(/^2watched in the week of [^,]+, 0 finished, 2 still going$/);
  });

  it("keeps the weekly chart a fixed height, whatever the list beside it", async () => {
    // It used to stretch to match Who's watching: on a server with ten people listed, the bars grew
    // to ~440px and a 21-watch week filled half the screen. jsdom has no layout, so the classes are
    // what can be pinned here.
    getReport.mockResolvedValue({
      ...REPORT,
      trend: [
        { start: "2026-07-06", watched: 9, finished: 4 },
        { start: "2026-07-13", watched: 2, finished: 0 },
        { start: "2026-08-10", watched: 5, finished: 5 },
      ],
    });
    renderReport();

    const [column] = await screen.findAllByTestId("trend-bar");
    const bars = (column as HTMLElement).parentElement as HTMLElement;
    expect(bars).toHaveClass("h-40");
    expect(bars).not.toHaveClass("flex-1");
  });

  it("shows a count and a way to see active watchers past the first 5, instead of silently hiding them", async () => {
    // A capped list must count the people it leaves out and offer a way to see them, as the IDLE
    // half of this same list does.
    const many = Array.from({ length: 12 }, (_, i) =>
      reportPerson({
        id: i + 1,
        username: `user${i}`,
        display_name: `user${i}`,
        slug: `user${i}`,
        delivered: 5,
        watched: 12 - i,
        finished: Math.max(0, 6 - i),
      }),
    );
    getReport.mockResolvedValue({ ...REPORT, per_user: many });
    renderReport();

    // Five, so the list ends near the foot of the weekly chart beside it; ten left a chart-sized gap
    // under the chart on a real server.
    await screen.findByText("user0");
    expect(screen.getByText("user4")).toBeInTheDocument();
    // The rest are not silently dropped...
    expect(screen.queryByText("user5")).toBeNull();
    expect(screen.queryByText("user11")).toBeNull();
    // ...they're named and offered, the same way idle people already were. The label is POSITIONAL
    // ("show 2 more"), not a second claim — "2 more people watched something" reused the section's
    // own verb and read as a separate finding rather than the tail of the list above it.
    const toggle = screen.getByRole("button", {
      name: /Show 7 more people/i,
    });
    await userEvent.click(toggle);
    expect(screen.getByText("user5")).toBeInTheDocument();
    expect(screen.getByText("user11")).toBeInTheDocument();
  });

  it("folds away people with nothing watched in the window", async () => {
    getReport.mockResolvedValue({
      ...REPORT,
      per_user: [
        reportPerson({ id: 1, username: "sarah", display_name: "sarah", slug: "sarah", delivered: 6, watched: 3 }),
        reportPerson({ id: 2, username: "mike", display_name: "mike", slug: "mike", delivered: 80 }),
        reportPerson({ id: 3, username: "amy", display_name: "amy", slug: "amy", delivered: 95 }),
      ],
    });
    renderReport();

    await screen.findAllByText("sarah");
    // A wall of empty bars says nothing; it is one click away, not deleted.
    expect(screen.queryByText("mike")).toBeNull();

    await userEvent.click(
      screen.getByRole("button", {
        name: /2 people with none in this window/i,
      }),
    );

    expect(screen.getByText("mike")).toBeTruthy();
    expect(screen.getByText("amy")).toBeTruthy();
  });

  it("explains the empty state before anything is delivered", async () => {
    getReport.mockResolvedValue({
      ...REPORT,
      overall: {
        ...REPORT.overall,
        delivered: 0,
        watched: 0,
        // `finished` must come down with `watched`: it is a proven subset server-side, so
        // `watched: 0, finished: 3` is a payload the API cannot emit, and inheriting it left the
        // zero-watched branch of the Finished hint rendered by this test but asserted by nothing.
        finished: 0,
        landing: {
          ...LANDING,
          delivered: 0,
          watched: 0,
          finished: 0,
          rate: null,
        },
      },
      runs: { ...EMPTY.runs, total: 0, in_window: 0 },
      requests: { sent: 0, pending: 0, watched_after_sent: 0, old_unwatched: 0 },
      trend: [],
      per_user: [],
      per_row: [],
      recent: [],
    });
    renderReport();

    expect(
      await screen.findByText(/Nothing has been delivered yet/i),
    ).toBeTruthy();
  });

  it("leaves zero counts out of the requests strip", async () => {
    getReport.mockResolvedValue({ ...REPORT, requests: { sent: 0, pending: 4, watched_after_sent: 0, old_unwatched: 0 } });
    renderReport();

    const requests = await screen.findByRole("region", { name: "Requests" });
    expect(requests).toHaveTextContent("4 awaiting approval");
    expect(requests).not.toHaveTextContent(/0 sent|0 watched since/);
    expect(within(requests).queryByRole("link", { name: /Sent titles/ })).toBeNull();
  });

  it("states a zero week rather than dividing by it", async () => {
    getReport.mockResolvedValue({
      ...REPORT,
      overall: { ...REPORT.overall, watched: 0, finished: 0 },
    });
    renderReport();

    expect((await screen.findByTestId("verdict-watched")).textContent).toBe("0");
  });

  it("draws a finished segment inside each trend column", async () => {
    // `trend[].finished` reached the DOM through an untyped mock, so a fixture missing the field
    // produced `height: "NaN%"` — silently dropped by the CSSOM, with every test still green.
    // This asserts the segment is actually drawn, and drawn at a real height.
    //
    // Three weeks, supplied here rather than in the shared fixture: `Trend` short-circuits to a
    // single number below three points, so a one-week fixture renders no columns at all and every
    // column assertion becomes vacuous.
    getReport.mockResolvedValue({
      ...REPORT,
      trend: [
        { start: "2026-07-06", watched: 9, finished: 4 },
        { start: "2026-07-13", watched: 2, finished: 0 },
        { start: "2026-08-10", watched: 5, finished: 5 },
      ],
    });
    renderReport();
    await screen.findByTestId("verdict-watched");

    // The first week holds the busiest column, 9 watched with 4 finished: the finished segment is 4/9
    // of the column's height and what is still going sits on top of it.
    const [column] = screen.getAllByTestId("trend-bar");
    const [going, finished] = [...column!.children].map((el) => parseFloat((el as HTMLElement).style.height));
    expect(finished).toBeCloseTo((100 * 4) / 9);
    expect(going).toBeCloseTo((100 * 5) / 9);
  });

  it("distinguishes an empty window from an empty install", async () => {
    getReport.mockResolvedValue({
      ...REPORT,
      overall: {
        ...REPORT.overall,
        delivered: 0,
        watched: 0,
        // `finished` must come down with `watched`: it is a proven subset server-side, so
        // `watched: 0, finished: 3` is a payload the API cannot emit, and inheriting it left the
        // zero-watched branch of the Finished hint rendered by this test but asserted by nothing.
        finished: 0,
        landing: {
          ...LANDING,
          delivered: 0,
          watched: 0,
          finished: 0,
          rate: null,
        },
      },
      per_user: [],
      per_row: [],
      recent: [],
    });
    renderReport();

    // 3 runs exist, so "nothing yet" would be a lie — the window is just too short.
    expect(
      await screen.findByText(
        /No picks delivered or watched in the last 30 days/i,
      ),
    ).toBeTruthy();
  });
});

describe("Sync now", () => {
  it("re-enables after a successful sync instead of sticking on 'Syncing…' forever", async () => {
    // A button disabled on `isSuccess`, or labelled from it, would stay disabled and read
    // "Syncing…" until the page was reloaded.
    let resolveSync!: (v: { started: boolean; job_id: number }) => void;
    syncWatched.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveSync = resolve;
        }),
    );
    renderReport();
    await screen.findByTestId("verdict-watched");

    await userEvent.click(screen.getByRole("button", { name: /Sync now/i }));
    expect(
      await screen.findByRole("button", { name: /Syncing…/i }),
    ).toBeDisabled();

    resolveSync({ started: true, job_id: 1 });

    const again = await screen.findByRole("button", { name: /Sync now/i });
    expect(again).toBeEnabled();
  });

  it("shows an error and re-enables the button when the sync can't be started", async () => {
    // The old version had no isError branch at all — a failed POST looked identical to nothing
    // having happened.
    syncWatched.mockRejectedValueOnce(new Error("boom"));
    renderReport();
    await screen.findByTestId("verdict-watched");

    await userEvent.click(screen.getByRole("button", { name: /Sync now/i }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      /Couldn.t start the sync/i,
    );
    expect(screen.getByRole("button", { name: /Try again/i })).toBeEnabled();
  });
});

describe("the window selector on a young install", () => {
  it("explains why the numbers don't move when every window covers all the data", async () => {
    // 3 runs' worth of picks a few days old: 7 / 30 / 90 / all return identical figures, so pressing
    // a button changes nothing on screen and reads as a broken control. This line is the difference
    // between "it's broken" and "there isn't older data yet".
    getReport.mockResolvedValue({
      ...REPORT,
      since: "2026-06-29T00:00:00Z",
      first_pick: "2026-07-28T00:00:00Z", // newer than the window start
    });
    renderReport();

    expect(
      await screen.findByText(/only been recording since/i),
    ).toBeInTheDocument();
  });

  it("says nothing once there IS history older than the window", async () => {
    getReport.mockResolvedValue({
      ...REPORT,
      since: "2026-06-29T00:00:00Z",
      first_pick: "2026-01-01T00:00:00Z", // older than the window start
    });
    renderReport();

    await screen.findByTestId("verdict-watched");
    expect(screen.queryByText(/only been recording since/i)).toBeNull();
  });

  it("says nothing on the all-time window, which cannot be narrower than the data", async () => {
    getReport.mockResolvedValue({
      ...REPORT,
      window: "all" as ReportWindow,
      since: null,
      first_pick: "2026-07-28T00:00:00Z",
    });
    renderReport();

    await screen.findByTestId("verdict-watched");
    expect(screen.queryByText(/only been recording since/i)).toBeNull();
  });
});

describe("ImpactReport — recently watched", () => {
  it("caps the list and offers the rest, instead of dropping them silently", async () => {
    // The server sends up to 20 (`report_service._recent_watches`) and the page sliced to 12, so
    // eight were dropped with no count and no disclosure — a bounded feed reading as a full history.
    const many = Array.from({ length: 20 }, (_, i) =>
      recentWatch({
        username: `user${i}`,
        display_name: `User ${i}`,
        title: `Title ${i}`,
        watched_at: new Date(Date.now() - i * 3600_000).toISOString(),
      }),
    );
    getReport.mockResolvedValue({ ...REPORT, recent: many });
    renderReport();

    expect(await screen.findByText("Title 0")).toBeInTheDocument();
    expect(screen.getByText("Title 4")).toBeInTheDocument();
    // The sixth onwards are behind "See all", not discarded...
    expect(screen.queryByText("Title 5")).toBeNull();
    expect(screen.queryByText("Title 19")).toBeNull();

    await userEvent.click(screen.getByRole("button", { name: /See all 20/i }));

    expect(screen.getByText("Title 5")).toBeInTheDocument();
    expect(screen.getByText("Title 19")).toBeInTheDocument();
  });

  it("offers no See all for a short feed", async () => {
    getReport.mockResolvedValue({ ...REPORT, recent: [recentWatch({ watched_at: new Date().toISOString() })] });
    renderReport();

    expect(await screen.findByText("Recently watched")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /See all/i })).toBeNull();
  });
});

describe("ImpactReport — titles shown as titles", () => {
  it.each([
    ["7", "Last 7 days, by number of people"],
    ["all", "All time, by number of people"],
  ] as const)("says what Most watched covers over %s", async (window, words) => {
    getReport.mockResolvedValue({ ...REPORT, window });
    renderReport();

    const panel = (await screen.findByRole("heading", { name: "Most watched from your rows" })).parentElement!;
    expect(panel).toHaveTextContent(words);
  });

  it("shows Most watched as posters with rank, title and faces", async () => {
    // It was a bare "Ted Lasso · 10 watchers" list: nothing said what a title was, and nothing let
    // you look one up.
    renderReport();

    const shelf = await screen.findByRole("list", { name: "Most watched from your rows" });
    const item = within(shelf).getAllByRole("listitem")[0]!;
    expect(item.querySelector("img")?.getAttribute("src")).toBe("/api/picks/7007/poster");
    expect(item).toHaveTextContent("1");
    expect(item).toHaveTextContent("Dune: Part Two");
    expect(item).toHaveTextContent("3 watchers");
    // Faces for the first few watchers, named for screen readers and on hover.
    expect(within(item).getByTitle("Sarah H")).toBeTruthy();
    expect(within(item).getByTitle("Mike")).toBeTruthy();
    // No source logos on the tile: three coloured marks per poster were the loudest thing on the page.
    expect(within(item).queryByRole("link")).toBeNull();
  });

  it("keeps each tile's screen-reader text inside the scrolling shelf", async () => {
    // The sr-only watcher count is absolutely positioned; with no positioned tile around it, it
    // escapes the shelf's overflow clip and widened the whole page on a phone (593px at 390).
    renderReport();

    const shelf = await screen.findByRole("list", { name: "Most watched from your rows" });
    for (const item of within(shelf).getAllByRole("listitem")) {
      expect(item.className).toMatch(/\brelative\b/);
    }
  });

  it("names the row each Most watched title came from, and counts them when there are several", async () => {
    const [top] = REPORT.top_titles;
    getReport.mockResolvedValue({
      ...REPORT,
      top_titles: [top!, { ...top!, tmdb_id: 2, title: "Arrival", rows: ["Popular on SFLIX", "Picked for You"] }],
    });
    renderReport();

    const shelf = await screen.findByRole("list", { name: "Most watched from your rows" });
    const [one, two] = within(shelf).getAllByRole("listitem");
    expect(within(one!).getByText("From Popular on SFLIX")).toBeInTheDocument();
    expect(within(two!).getByText("From 2 rows")).toHaveAttribute("title", "Popular on SFLIX, Picked for You");
  });

  it.each([
    ["7", "day", "Watches per day", "Last 7 days"],
    ["90", "week", "Watches per week", "Last 90 days"],
    ["all", "month", "Watches per month", "All time"],
  ] as const)("titles the %s window's chart by its unit and range", async (window, trend_unit, title, hint) => {
    getReport.mockResolvedValue({ ...REPORT, window, trend_unit });
    renderReport();

    expect(await screen.findByRole("heading", { name: title })).toBeInTheDocument();
    expect(screen.getByText(hint, { selector: "p, span" })).toBeInTheDocument();
  });

  it.each([
    // Either order, and "Sep" or "Sept": the words follow the machine's locale.
    ["day", "on", "(1 Sept?|Sept? 1)", /^(1 Jul|Jul 1)$/],
    ["month", "in", "Sept? 2026", /^Jul 2026$/],
  ] as const)("reads out and dates %s bars in their own words", async (trend_unit, preposition, last, first) => {
    const trend = ["2026-07-01", "2026-08-01", "2026-09-01"].map((start) => ({ start, watched: 2, finished: 1 }));
    getReport.mockResolvedValue({ ...REPORT, trend_unit, trend });
    renderReport();

    expect(await screen.findByText(new RegExp(`watched ${preposition} ${last}, 1 finished`))).toBeInTheDocument();
    expect(screen.getByText(first)).toBeInTheDocument();
  });

  it("says a quiet window had no watches without claiming there never were any", async () => {
    getReport.mockResolvedValue({ ...REPORT, window: "7", trend_unit: "day", trend: [] });
    renderReport();

    expect(await screen.findByText("No watches in the last 7 days.")).toBeInTheDocument();
  });

  it("gives each recent watch its poster, title, person and row", async () => {
    renderReport();

    const feed = await screen.findByRole("list", { name: "Recently watched from Shortlist" });
    const line = within(feed).getByText("Dune: Part Two").closest("li")!;
    expect(line.querySelector("img")?.getAttribute("src")).toBe("/api/picks/7007/poster");
    expect(within(line).getByRole("link", { name: "Sarah H" })).toHaveAttribute("href", "/users/42?tab=watched");
    expect(within(line).getByText("From ✨ Movies Picked for You")).toBeInTheDocument();
    expect(within(line).queryByRole("link", { name: /on TMDB/ })).toBeNull();
  });

  it("puts the figures first, then Requests, then the titles, then the people", async () => {
    renderReport();

    await screen.findByRole("list", { name: "Recently watched from Shortlist" });
    const wanted = ["Impact", "Requests", "Watches per week", "Most watched from your rows", "Who’s watching", "Recently watched"];
    const order = screen
      .getAllByRole("heading")
      .map((h) => h.textContent)
      .filter((t) => wanted.includes(t ?? ""));
    expect(order).toEqual(wanted);
  });

  it("sends the one Requests link to the Sent tab when nothing is waiting", async () => {
    getReport.mockResolvedValue({ ...REPORT, requests: { ...REPORT.requests, pending: 0 } });
    renderReport();

    const requests = await screen.findByRole("region", { name: "Requests" });
    expect(within(requests).getByRole("link", { name: /Sent titles/ })).toHaveAttribute("href", "/requests?tab=sent");
    expect(requests).not.toHaveTextContent("awaiting approval");
  });
});

describe("ImpactReport — the recent feed says which kind of watch it was", () => {
  function withRecent(
    recent: Partial<(typeof REPORT)["recent"][number]>[],
  ): void {
    getReport.mockResolvedValue({
      ...REPORT,
      recent: recent.map((r) => ({ ...REPORT.recent[0]!, ...r })),
    });
  }

  it("says a series is still being watched when nobody saw it out", async () => {
    withRecent([{ title: "Love, Death & Robots", media_type: "show", finished_at: null }]);
    renderReport();

    const line = await screen.findByText(/Love, Death & Robots/);
    expect(line.closest("li")).toHaveTextContent("Still watching");
  });

  it("says nothing more for a series they saw out, or a film", async () => {
    withRecent([
      { title: "Fleabag", media_type: "show", finished_at: new Date().toISOString() },
      { title: "The Martian", media_type: "movie", finished_at: null },
    ]);
    renderReport();

    for (const title of ["Fleabag", "The Martian"]) {
      const line = (await screen.findByText(title)).closest("li");
      expect(line).not.toHaveTextContent("Still watching");
    }
  });
});

describe("ImpactReport — the engagement split", () => {
  it("counts everyone who was lost after pressing play, in the verdict itself", async () => {
    // 2 dropped + 1 bounced. One number, because the question is "how many did we lose after they
    // pressed play" — the split is not worth a second figure in a sentence.
    getReport.mockResolvedValue(REPORT);
    renderReport();

    const card = await screen.findByTestId("verdict");
    expect(card.textContent).toMatch(/3\s*gave up part-way/);
  });

  it("says nothing about giving up when nobody did", async () => {
    // A dashboard printing "0 gave up" every day teaches you to stop reading the line that matters
    // on the day it is not zero. It was a tile that could only ever read zero on most servers.
    getReport.mockResolvedValue({
      ...REPORT,
      overall: { ...REPORT.overall, bounced: 0, dropped: 0 },
    });
    renderReport();

    await screen.findByTestId("verdict-watched");
    expect(screen.queryByText(/gave up part-way/)).toBeNull();
  });

  it("counts PEOPLE who watched a pick, in four facts on one row", async () => {
    renderReport();

    expect(await screen.findByText("People watching from rows")).toBeTruthy();
    const card = screen.getByTestId("verdict");
    expect(card).toHaveTextContent("Watched from rows");
    expect(card).toHaveTextContent("Finished");
    expect(card).toHaveTextContent("Typical time to watch");
  });

  it.each([
    [3.3, "3 days"],
    [1.2, "1 day"],
    [0.6, "Under 1 day"],
  ])("reads %s days to watch as %s, counted from joining the row", async (median_days_to_watch, words) => {
    getReport.mockResolvedValue({ ...REPORT, overall: { ...REPORT.overall, median_days_to_watch } });
    renderReport();

    expect((await screen.findByTestId("verdict-time")).textContent).toBe(words);
    expect(screen.getByTestId("verdict")).toHaveTextContent("after joining their row");
  });

  it("shows a dash for the time to watch when no pick has been watched", async () => {
    getReport.mockResolvedValue({ ...REPORT, overall: { ...REPORT.overall, median_days_to_watch: null } });
    renderReport();
    expect((await screen.findByTestId("verdict-time")).textContent).toBe("\u2014");
    expect(screen.getByTestId("verdict")).not.toHaveTextContent("after joining their row");
  });
});

describe("ImpactReport — loading and updating", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  /** Fake timers, so "asks for nothing more" is checked after everything due has run, not after a short sleep. */
  const onFakeTimers = () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    return userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  };
  const everythingDue = () => act(() => vi.advanceTimersByTimeAsync(5000));

  it("shows the labelled skeleton while nothing is cached", () => {
    getReport.mockReturnValue(new Promise(() => {}));

    renderReport();

    expect(screen.getByRole("status", { name: "Loading the impact report" })).toBeInTheDocument();
    expect(screen.queryByText("Updating…")).not.toBeInTheDocument();
  });

  it("shows the remembered report immediately, with Updating… until the fetch lands", async () => {
    localStorage.setItem("shortlist.report.v3.30", JSON.stringify(REPORT));
    let resolve!: (value: EffectivenessReport) => void;
    getReport.mockReturnValue(new Promise<EffectivenessReport>((r) => (resolve = r)));

    renderReport();

    expect(await screen.findByTestId("verdict")).toBeInTheDocument();
    expect(screen.queryByRole("status", { name: "Loading the impact report" })).not.toBeInTheDocument();
    expect(screen.getByText("Updating…")).toBeInTheDocument();

    resolve(REPORT);
    await vi.waitFor(() => expect(screen.queryByText("Updating…")).not.toBeInTheDocument());
    expect(screen.getByTestId("verdict")).toBeInTheDocument();
  });

  it("keeps the previous window on screen while the next one loads", async () => {
    getReport.mockImplementation((window) =>
      window === "30" ? Promise.resolve(REPORT) : new Promise(() => {}),
    );
    renderReport();
    await screen.findByTestId("verdict");
    expect(screen.queryByText("Updating…")).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "90 days" }));

    expect(await screen.findByText("Updating…")).toBeInTheDocument();
    expect(screen.getByTestId("verdict")).toBeInTheDocument();
    expect(screen.queryByRole("status", { name: "Loading the impact report" })).not.toBeInTheDocument();
  });

  it("does not remember placeholder data under the new window's key", async () => {
    getReport.mockImplementation((window) =>
      window === "30" ? Promise.resolve(REPORT) : new Promise(() => {}),
    );
    renderReport();
    await screen.findByTestId("verdict");

    await userEvent.click(screen.getByRole("button", { name: "90 days" }));
    await screen.findByText("Updating…");

    expect(localStorage.getItem("shortlist.report.v3.30")).not.toBeNull();
    expect(localStorage.getItem("shortlist.report.v3.90")).toBeNull();
  });

  it("shows the remembered report for the selected window over the previous window's", async () => {
    const cached90 = { ...REPORT, window: "90" as ReportWindow };
    localStorage.setItem("shortlist.report.v3.90", JSON.stringify(cached90));
    getReport.mockImplementation((window) =>
      window === "30" ? Promise.resolve(REPORT) : new Promise(() => {}),
    );
    renderReport();
    await screen.findByTestId("verdict");

    await userEvent.click(screen.getByRole("button", { name: "90 days" }));

    await screen.findByText("Updating…");
    expect(screen.getByTestId("verdict").parentElement?.className).not.toContain("opacity-60");
    expect(screen.getByTestId("verdict").querySelector(".opacity-60")).toBeNull();
  });

  it("loads the other windows once the selected one is in, one at a time", async () => {
    const land = new Map<ReportWindow, () => void>();
    getReport.mockImplementation(
      (window = "30") => new Promise((resolve) => land.set(window, () => resolve({ ...REPORT, window }))),
    );
    renderReport();
    const asked = () => getReport.mock.calls.map(([window]) => window);

    await vi.waitFor(() => expect(asked()).toEqual(["30"]));
    land.get("30")!();
    await vi.waitFor(() => expect(asked()).toEqual(["30", "7"]));
    land.get("7")!();
    await vi.waitFor(() => expect(asked()).toEqual(["30", "7", "90"]));
    land.get("90")!();
    await vi.waitFor(() => expect(asked()).toEqual(["30", "7", "90", "all"]));
  });

  it("holds the rest back while a window switched to is still loading", async () => {
    const user = onFakeTimers();
    const land = new Map<ReportWindow, () => void>();
    getReport.mockImplementation(
      (window = "30") => new Promise((resolve) => land.set(window, () => resolve({ ...REPORT, window }))),
    );
    renderReport();
    const asked = () => getReport.mock.calls.map(([window]) => window);
    await vi.waitFor(() => expect(asked()).toEqual(["30"]));
    land.get("30")!();
    await vi.waitFor(() => expect(asked()).toEqual(["30", "7"]));

    await user.click(screen.getByRole("button", { name: "All time" }));
    expect(asked()).toEqual(["30", "7", "all"]);
    land.get("7")!();
    await vi.waitFor(() => expect(localStorage.getItem("shortlist.report.v3.7")).not.toBeNull());
    await everythingDue();
    expect(asked()).toEqual(["30", "7", "all"]);

    land.get("all")!();
    await vi.waitFor(() => expect(asked()).toEqual(["30", "7", "all", "90"]));
  });

  it("refreshes only the window on screen when a watch comes in", async () => {
    onFakeTimers();
    // Slow enough for the page to be seen updating: the others would start as that ends.
    getReport.mockImplementation(
      (window = "30") => new Promise((resolve) => setTimeout(() => resolve({ ...REPORT, window }), 10)),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderReport(client);
    await vi.waitFor(() => expect(localStorage.getItem("shortlist.report.v3.all")).not.toBeNull());
    getReport.mockClear();

    await client.invalidateQueries({ queryKey: queryKeys.report });
    await everythingDue();

    expect(getReport.mock.calls).toEqual([["30"]]);
  });

  it("forgets a report still on its way at sign-out, and asks for no more", async () => {
    onFakeTimers();
    const land = new Map<ReportWindow, () => void>();
    getReport.mockImplementation(
      (window = "30") => new Promise((resolve) => land.set(window, () => resolve({ ...REPORT, window }))),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderReport(client);
    await vi.waitFor(() => expect(land.has("30")).toBe(true));
    land.get("30")!();
    await vi.waitFor(() => expect(land.has("7")).toBe(true));

    // What the sign-out button does.
    clearCachedReports();
    client.clear();
    land.get("7")!();
    await everythingDue();

    expect(localStorage).toHaveLength(0);
    expect(getReport).toHaveBeenCalledTimes(2);
  });

  it("shows a window loaded ahead at once, with nothing left to update", async () => {
    getReport.mockImplementation((window = "30") =>
      Promise.resolve({ ...REPORT, window, overall: { ...REPORT.overall, watched: window === "all" ? 597 : 41 } }),
    );
    renderReport();
    await vi.waitFor(() => expect(localStorage.getItem("shortlist.report.v3.all")).not.toBeNull());

    await userEvent.click(screen.getByRole("button", { name: "All time" }));

    expect(screen.getByTestId("verdict-watched").textContent).toBe("597");
    expect(screen.queryByText("Updating…")).not.toBeInTheDocument();
    expect(getReport).toHaveBeenCalledTimes(4);
  });

  it("asks again on the switch when loading a window ahead failed", async () => {
    let failing = true;
    getReport.mockImplementation((window = "30") =>
      window === "90" && failing ? Promise.reject(new Error("busy")) : Promise.resolve({ ...REPORT, window }),
    );
    renderReport();
    // "all" comes after "90", so the failure has been and gone.
    await vi.waitFor(() => expect(getReport).toHaveBeenCalledWith("all"));
    expect(screen.getByTestId("verdict")).toBeInTheDocument();
    failing = false;

    await userEvent.click(screen.getByRole("button", { name: "90 days" }));

    expect(await screen.findByText("Last 90 days, by number of people")).toBeInTheDocument();
  });

  it("dims the figures while another window's report stands in", async () => {
    getReport.mockImplementation((window) =>
      window === "30" ? Promise.resolve(REPORT) : new Promise(() => {}),
    );
    renderReport();
    await screen.findByTestId("verdict");
    expect(document.querySelector(".opacity-60")).toBeNull();

    await userEvent.click(screen.getByRole("button", { name: "90 days" }));

    await screen.findByText("Updating…");
    expect(document.querySelectorAll(".opacity-60.motion-reduce\\:transition-none").length).toBeGreaterThan(0);
  });
});

describe("ImpactReport — the Finished card's still-going remainder", () => {
  // REPORT: 41 watched, 32 finished, 1 bounced + 2 dropped, so 41 - 32 - 3 = 6 are still going.
  it("names the people still watching beside those who gave up", async () => {
    getReport.mockResolvedValue(REPORT);
    renderReport();

    const card = await screen.findByTestId("verdict");
    expect(card.textContent).toMatch(/3\s*gave up part-way.*6 still going/s);
  });

  it("says only 'still going' when nobody gave up", async () => {
    getReport.mockResolvedValue({ ...REPORT, overall: { ...REPORT.overall, bounced: 0, dropped: 0 } });
    renderReport();

    const card = await screen.findByTestId("verdict");
    expect(card.textContent).toMatch(/9 still going/);
  });

  it("shows no sub-line when everything watched was finished", async () => {
    getReport.mockResolvedValue({
      ...REPORT,
      overall: { ...REPORT.overall, watched: 32, finished: 32, bounced: 0, dropped: 0 },
    });
    renderReport();

    const card = await screen.findByTestId("verdict");
    expect(card.textContent).not.toMatch(/still going/);
  });

  it("never prints a negative remainder", async () => {
    getReport.mockResolvedValue({
      ...REPORT,
      overall: { ...REPORT.overall, watched: 10, finished: 9, bounced: 3, dropped: 0 },
    });
    renderReport();

    const card = await screen.findByTestId("verdict");
    expect(card.textContent).not.toMatch(/-\d+ still going/);
    expect(card.textContent).not.toMatch(/still going/);
  });
});

describe("ImpactReport — disabled people in Who's watching", () => {
  it("leaves an idle disabled person out of the none-in-this-window list, and tags a disabled watcher", async () => {
    getReport.mockResolvedValue({
      ...REPORT,
      per_user: [
        reportPerson({ delivered: 5,  id: 1, username: "sarah", display_name: "Sarah", slug: "sarah", watched: 3, finished: 1 }),
        reportPerson({ delivered: 5,  id: 2, username: "gone", display_name: "Gone", slug: "gone", watched: 2, enabled: false }),
        reportPerson({ delivered: 5,  id: 3, username: "mike", display_name: "Mike", slug: "mike" }),
        reportPerson({ delivered: 5,  id: 4, username: "off", display_name: "Off", slug: "off", enabled: false }),
      ],
    });
    renderReport();

    await screen.findAllByText("Sarah");
    expect(screen.getByText("(disabled)")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /1 person with none in this window/i }));
    expect(screen.getByText("Mike")).toBeInTheDocument();
    expect(screen.queryByText("Off")).toBeNull();
  });
});

describe("ImpactReport — the two-tone bars have a key", () => {
  it("gives the weekly chart and the people list one legend each", async () => {
    getReport.mockResolvedValue({
      ...REPORT,
      trend: [
        { start: "2026-06-29", watched: 4, finished: 3 },
        { start: "2026-07-06", watched: 5, finished: 3 },
        { start: "2026-07-13", watched: 6, finished: 4 },
      ],
    });
    renderReport();

    await screen.findAllByText("Sarah H");
    const legends = screen.getAllByTestId("split-legend");
    expect(legends).toHaveLength(2);
    for (const legend of legends) {
      expect(legend).toHaveTextContent("Finished");
      expect(legend).toHaveTextContent("Still going");
    }
  });
});
