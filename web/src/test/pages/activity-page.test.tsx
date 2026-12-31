/**
 * Activity: what used to be the Jobs and Logs pages, plus the record of every change Shortlist made on
 * Plex, as tabs of one page.
 *
 * The tab lives in `?tab=` so a link can open any one (the old /jobs and /logs redirect here), and
 * anything that is not a known tab falls back to Jobs rather than an empty page. The Jobs, Job history
 * and Log panels are the old pages' bodies and are covered by `jobs-page.test.tsx` and
 * `logs-page.test.tsx`; the "Changes on Plex" table is covered here.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ChangesOnPlex } from "@/components/activity/changes-on-plex";
import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import type { AuditEvent, Run } from "@/lib/types";
import { ActivityPage } from "@/pages/activity";

vi.mock("@/pages/jobs", () => ({
  JobsPanel: () => <p>jobs panel</p>,
  JobHistoryPanel: () => <p>job history panel</p>,
}));
vi.mock("@/pages/logs", () => ({ LogsPanel: () => <p>log panel</p> }));

const { clearErrors, getClearedErrors, getEventLog, getJobCatalog, getRuns, getSettings, listCollections, getUsers } = vi.hoisted(() => ({
  clearErrors: vi.fn(),
  getClearedErrors: vi.fn(),
  getJobCatalog: vi.fn(),
  getEventLog: vi.fn(),
  getRuns: vi.fn(),
  getSettings: vi.fn(),
  listCollections: vi.fn(),
  getUsers: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      getEventLog: (params: unknown) => getEventLog(params),
      clearErrors: (throughId: number) => clearErrors(throughId),
      getClearedErrors: () => getClearedErrors(),
      getRuns: () => getRuns(),
      getSettings: () => getSettings(),
      listCollections: () => listCollections(),
      getUsers: () => getUsers(),
      getJobCatalog: () => getJobCatalog(),
    },
  };
});

function Where() {
  const location = useLocation();
  return <output data-testid="where">{location.search}</output>;
}

function client() {
  return new QueryClient({ defaultOptions: { queries: { retry: false } } });
}

function renderAt(path: string) {
  render(
    <QueryClientProvider client={client()}>
      <MemoryRouter initialEntries={[path]}>
        <ActivityPage />
        <Where />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("ActivityPage", () => {
  beforeEach(() => {
    getEventLog.mockReset();
    getEventLog.mockResolvedValue([]);
    getClearedErrors.mockReset();
    getClearedErrors.mockResolvedValue({ cleared_through_id: 0, hidden: false });
    getRuns.mockResolvedValue([]);
    getSettings.mockResolvedValue({});
    listCollections.mockResolvedValue([]);
    getUsers.mockResolvedValue([]);
  });

  it("opens on Jobs, under one header for the whole page", () => {
    renderAt("/activity");

    expect(screen.getByRole("heading", { level: 1, name: "Activity" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Jobs" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByText("jobs panel")).toBeInTheDocument();
    expect(screen.queryByText("log panel")).toBeNull();
  });

  it("has one level of tabs: the job history is a tab of the page, not a switch inside Jobs", () => {
    renderAt("/activity");

    expect(screen.getAllByRole("tab").map((tab) => tab.textContent)).toEqual([
      "Jobs",
      "Job history",
      "Log",
      "Changes on Plex",
      "Errors",
    ]);
  });

  it("opens straight on the Log for ?tab=log", () => {
    renderAt("/activity?tab=log");

    expect(screen.getByRole("tab", { name: "Log" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByText("log panel")).toBeInTheDocument();
    expect(screen.queryByText("jobs panel")).toBeNull();
  });

  it("opens the job history for ?tab=history", () => {
    renderAt("/activity?tab=history");

    expect(screen.getByRole("tab", { name: "Job history" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByText("job history panel")).toBeInTheDocument();
    expect(screen.queryByText("jobs panel")).toBeNull();
  });

  it("still opens the job history from an old ?view=activity link", () => {
    // The Jobs panel's own inner switch wrote `?tab=jobs&view=activity`, and /jobs?tab=activity
    // redirects to that address, so bookmarks and stored notification links carry it.
    renderAt("/activity?tab=jobs&view=activity&filter=failed");

    expect(screen.getByRole("tab", { name: "Job history" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByText("job history panel")).toBeInTheDocument();
  });

  it("opens the changes on Plex for ?tab=changes", async () => {
    renderAt("/activity?tab=changes");

    expect(screen.getByRole("tab", { name: "Changes on Plex" })).toHaveAttribute("aria-selected", "true");
    expect(await screen.findByText("Nothing has changed on Plex yet")).toBeInTheDocument();
  });

  it("lists the errors for ?tab=errors, each in a sentence", async () => {
    listCollections.mockResolvedValue([{ id: 4, slug: "explore", name: "Explore", fallback_name: "" }]);
    getUsers.mockResolvedValue([{ id: 9, slug: "robin", username: "robin" }]);
    getEventLog.mockResolvedValue([
      ev(5, "theme.rotate", { collection_id: 4, user_id: 9, action: "failed", detail: "The AI did not answer" }),
      ev(4, "user.departed.refused", { half: "disable", users: ["sam", "lee"], population: 3 }),
      ev(3, "theme.topped_up", { collection_id: 4, ok: false }),
      ev(2, "backup.restore_failed", { backup: "shortlist_old.db" }),
      ev(1, "requests.failed", { detail: "Radarr unreachable" }),
    ]);

    renderAt("/activity?tab=errors");

    expect(await screen.findByText("A theme change failed: The AI did not answer")).toBeInTheDocument();
    expect(getEventLog).toHaveBeenCalledWith({ errors: true, beforeId: undefined, limit: 200 });
    expect(screen.getByText(/did not switch anyone off\. Remove anyone who has really left/)).toBeInTheDocument();
    expect(screen.getByText("Adding titles to the theme failed")).toBeInTheDocument();
    expect(screen.getByText("Restoring the backup failed, so the previous database is still in use")).toBeInTheDocument();
    expect(screen.getByText(/nothing was sent to your download apps: Radarr unreachable/)).toBeInTheDocument();
    await waitFor(() => expect(screen.getAllByText("Explore")).toHaveLength(2));
    expect(screen.getByText("robin")).toBeInTheDocument();
  });

  it("says so when there are no errors", async () => {
    renderAt("/activity?tab=errors");

    expect(await screen.findByText("No errors")).toBeInTheDocument();
  });

  it("clears the errors up to the newest one on screen", async () => {
    getEventLog.mockResolvedValueOnce([ev(9, "requests.failed", {}), ev(4, "requests.failed", {})]);
    getEventLog.mockResolvedValue([]);
    clearErrors.mockResolvedValue({ cleared_through_id: 9 });
    renderAt("/activity?tab=errors");

    await userEvent.click(await screen.findByRole("button", { name: "Clear errors" }));

    expect(clearErrors).toHaveBeenCalledWith(9);
    expect(await screen.findByText("No errors")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Clear errors" })).not.toBeInTheDocument();
  });

  it("says when the errors could not be cleared, and keeps them", async () => {
    getEventLog.mockResolvedValue([ev(9, "requests.failed", {})]);
    clearErrors.mockRejectedValue(new ApiError(500, "The database is locked."));
    renderAt("/activity?tab=errors");

    await userEvent.click(await screen.findByRole("button", { name: "Clear errors" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("The database is locked.");
    expect(screen.getByRole("button", { name: "Clear errors" })).toBeEnabled();
    expect(screen.getByText(/nothing was sent to your download apps/)).toBeInTheDocument();
  });

  it("offers cleared errors back, and hides them again", async () => {
    getClearedErrors.mockResolvedValue({ cleared_through_id: 9, hidden: true });
    getEventLog.mockImplementation((params: { includeCleared?: boolean }) =>
      Promise.resolve(params.includeCleared ? [ev(9, "requests.failed", {})] : []),
    );
    renderAt("/activity?tab=errors");

    await userEvent.click(await screen.findByRole("button", { name: "Show cleared errors" }));

    expect(await screen.findByText(/nothing was sent to your download apps/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Clear errors" })).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Hide cleared errors" }));

    expect(await screen.findByText("No errors")).toBeInTheDocument();
  });

  it("offers nothing to show when nothing has been cleared", async () => {
    renderAt("/activity?tab=errors");

    expect(await screen.findByText("No errors")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /cleared errors/ })).not.toBeInTheDocument();
  });

  it("falls back to Jobs for a tab it does not know", () => {
    renderAt("/activity?tab=timeline");

    expect(screen.getByRole("tab", { name: "Jobs" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByText("jobs panel")).toBeInTheDocument();
  });

  it("switches tabs from the keyboard and records the choice in the address", async () => {
    renderAt("/activity?tab=jobs");

    screen.getByRole("tab", { name: "Jobs" }).focus();
    await userEvent.keyboard("{ArrowRight}");

    expect(screen.getByRole("tab", { name: "Job history" })).toHaveFocus();
    expect(screen.getByText("job history panel")).toBeInTheDocument();
    expect(screen.getByTestId("where")).toHaveTextContent("?tab=history");
  });

  it("drops the Jobs tab's own view and filter when moving to the Log", async () => {
    renderAt("/activity?tab=jobs&view=activity&filter=failed");

    await userEvent.click(screen.getByRole("tab", { name: "Log" }));

    expect(screen.getByTestId("where").textContent).toBe("?tab=log");
  });
});

// --- Changes on Plex ------------------------------------------------------------------------------

function ev(id: number, scope: string, message: Record<string, unknown>, ts = "2026-10-03T02:31:00+00:00"): AuditEvent {
  return { id, ts, level: "info", scope, message };
}

const RUN_12: Run = {
  id: 12,
  started_at: "2026-10-03T02:30:00+00:00",
  began_at: "2026-10-03T02:30:00+00:00",
  finished_at: "2026-10-03T02:32:00+00:00",
  status: "ok",
  trigger: "schedule",
  dry_run: false,
  error: null,
  privacy: null,
  promotion_blockers: [],
  stats: { users_ok: 4, users_error: 0 },
} as unknown as Run;

const SHARE_MERGE = ev(40, "run.privacy_sync", {
  run_id: 12,
  dry_run: false,
  plex_account_id: 501,
  username: "mike",
  fields: { filterMovies: { before: "", after: "label!=shortlist_kid" } },
});

const KID_ROW = ev(39, "run.user", {
  run_id: 12,
  dry_run: false,
  user: "kid",
  status: "ok",
  diff: { added: ["Arrival", "Dune"], removed: [], deleted: [], duplicates_removed: [], collection_title: "Movies Picked for You", created: true },
  error: null,
});

const MIKE_UNCHANGED = ev(38, "run.user", {
  run_id: 12,
  dry_run: false,
  user: "mike",
  status: "ok",
  diff: { added: [], removed: [], kept: ["Heat"], deleted: [], duplicates_removed: [], collection_title: "Movies Picked for You", created: false },
  error: null,
});

const DRY_MERGE = ev(
  20,
  "run.privacy_sync",
  {
    run_id: 9,
    dry_run: true,
    plex_account_id: 502,
    username: "jess",
    fields: { filterMovies: { before: "", after: "label!=shortlist_sarah" } },
  },
  "2026-10-02T08:02:44+00:00",
);

function renderChanges() {
  const queryClient = client();
  render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <ChangesOnPlex />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return queryClient;
}

describe("ChangesOnPlex", () => {
  beforeEach(() => {
    getEventLog.mockReset();
    getRuns.mockReset();
    getRuns.mockResolvedValue([RUN_12]);
    getSettings.mockReset();
    getSettings.mockResolvedValue({ "events.retention": 0 });
    listCollections.mockResolvedValue([]);
    getUsers.mockResolvedValue([]);
    getJobCatalog.mockResolvedValue([]);
  });

  it("heads a job's changes with the name the Jobs tab gives it", async () => {
    getJobCatalog.mockResolvedValue([{ kind: "rows.visibility", label: "Show and hide rows for today" }]);
    getEventLog.mockResolvedValue([ev(1, "run.privacy_sync", { ...SHARE_MERGE.message, run_id: undefined, job: "rows.visibility" })]);
    renderChanges();

    expect(await screen.findByText("Job: Show and hide rows for today")).toBeInTheDocument();
  });

  it("fills {user} in a row's title with the name their rows show, not the owner's name for them", async () => {
    const called = { rows: { name: "Sal" } };
    getUsers.mockResolvedValue([{ id: 9, slug: "sarah", username: "sarah", display_name: "Sarah H", called }]);
    const diff = { ...(KID_ROW.message.diff as object), collection_title: "{user}'s picks" };
    getEventLog.mockResolvedValue([{ ...KID_ROW, message: { ...KID_ROW.message, user: "sarah", diff } }]);
    renderChanges();

    expect(await screen.findByText("Sal's picks")).toBeInTheDocument();
    expect(screen.getByText("Sarah H")).toBeInTheDocument();
  });

  it("asks the server for the Plex writes only, one page at a time", async () => {
    getEventLog.mockResolvedValue([SHARE_MERGE]);
    renderChanges();

    await screen.findByText("mike");
    expect(getEventLog).toHaveBeenCalledWith({ plexWrites: true, beforeId: undefined, limit: 200 });
  });

  it("groups changes under the run that made them, newest first, with the run's own facts", async () => {
    getEventLog.mockResolvedValue([SHARE_MERGE, KID_ROW, DRY_MERGE]);
    renderChanges();

    const header = await screen.findByText(/Run #12/);
    const headerRow = header.closest("tr") as HTMLElement;
    expect(headerRow).toHaveTextContent(/Scheduled, 4 people/);
    const rows = screen.getAllByRole("row").map((row) => row.textContent ?? "");
    const at = (text: string) => rows.findIndex((row) => row.includes(text));
    // Run #12's header, then its two changes, then the older dry run's header and change.
    expect(at("Run #12")).toBeLessThan(at("Share filter merged"));
    expect(at("Share filter merged")).toBeLessThan(at("+2 titles, collection created"));
    expect(at("+2 titles, collection created")).toBeLessThan(at("Run #9"));
    expect(rows[at("Run #9") + 1]).toMatch(/Dry run/);
  });

  it("sets filter rules in the code face and marks only the dry runs", async () => {
    getEventLog.mockResolvedValue([SHARE_MERGE, DRY_MERGE]);
    renderChanges();

    const rule = await screen.findByText("label!=shortlist_kid");
    expect(rule.tagName).toBe("CODE");
    const realRow = rule.closest("tr") as HTMLElement;
    expect(within(realRow).queryByText(/Real|Dry run/)).not.toBeInTheDocument();
    const dryRow = screen.getByText("label!=shortlist_sarah").closest("tr") as HTMLElement;
    expect(within(dryRow).getByText("Dry run")).toBeInTheDocument();
  });

  it("filters to real writes or dry runs", async () => {
    getEventLog.mockResolvedValue([SHARE_MERGE, DRY_MERGE]);
    renderChanges();
    await screen.findByText("mike");

    await userEvent.click(screen.getByRole("button", { name: "Dry run" }));
    expect(screen.queryByText("mike")).toBeNull();
    expect(screen.getByText("jess")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Real" }));
    expect(screen.getByText("mike")).toBeInTheDocument();
    expect(screen.queryByText("jess")).toBeNull();
  });

  it("filters by person, row or account", async () => {
    getEventLog.mockResolvedValue([SHARE_MERGE, KID_ROW]);
    renderChanges();
    await screen.findByText("mike");

    await userEvent.type(screen.getByRole("searchbox", { name: "Filter changes" }), "picked");

    expect(screen.getByText("kid")).toBeInTheDocument();
    expect(screen.queryByText("mike")).toBeNull();
  });

  it("counts a person's unchanged row in the run header instead of listing it", async () => {
    getEventLog.mockResolvedValue([SHARE_MERGE, KID_ROW, MIKE_UNCHANGED]);
    renderChanges();

    const header = (await screen.findByText(/Run #12/)).closest("tr") as HTMLElement;
    expect(header).toHaveTextContent("1 unchanged");
    expect(screen.queryByText(/Nothing changed on Plex/)).toBeNull();
  });

  it("opens the raw message from anywhere on the line", async () => {
    getEventLog.mockResolvedValue([SHARE_MERGE]);
    renderChanges();

    await userEvent.click(await screen.findByText("label!=shortlist_kid"));

    expect(await screen.findByRole("dialog")).toBeInTheDocument();
  });

  it("opens the raw message for any change", async () => {
    getEventLog.mockResolvedValue([SHARE_MERGE]);
    renderChanges();
    await screen.findByText("mike");

    await userEvent.click(screen.getByRole("button", { name: /mike.*show the recorded change/ }));

    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText(/"filterMovies"/)).toBeInTheDocument();
    expect(within(dialog).getByText(/run\.privacy_sync/)).toBeInTheDocument();
  });

  it("says how long the record is kept, and where to change it", async () => {
    getEventLog.mockResolvedValue([SHARE_MERGE]);
    renderChanges();

    expect(await screen.findByText(/Kept forever\./)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Change in Settings → System/ })).toHaveAttribute(
      "href",
      "/settings#advanced",
    );
  });

  it("says a shorter retention in months", async () => {
    getSettings.mockResolvedValue({ "events.retention": 6 });
    getEventLog.mockResolvedValue([SHARE_MERGE]);
    renderChanges();

    expect(await screen.findByText(/Kept for 6 months\./)).toBeInTheDocument();
  });

  it("says in words that a dry run's group wrote nothing when it lists no line", async () => {
    getEventLog.mockResolvedValue([ev(38, "run.user", { ...MIKE_UNCHANGED.message, dry_run: true })]);
    getRuns.mockResolvedValue([]);
    renderChanges();

    expect(await screen.findByText(/dry run, nothing written/)).toBeInTheDocument();
  });

  it("explains an empty record", async () => {
    getEventLog.mockResolvedValue([]);
    renderChanges();

    expect(await screen.findByText("Nothing has changed on Plex yet")).toBeInTheDocument();
  });

  it("says when nothing matches the filter, with a way back", async () => {
    getEventLog.mockResolvedValue([SHARE_MERGE]);
    renderChanges();
    await screen.findByText("mike");

    await userEvent.type(screen.getByRole("searchbox", { name: "Filter changes" }), "zzz");
    expect(screen.getByText("No changes match")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(screen.getByText("mike")).toBeInTheDocument();
  });

  it("offers a retry when the record cannot be read", async () => {
    getEventLog.mockRejectedValueOnce(new ApiError(500, "The database is locked."));
    getEventLog.mockResolvedValue([SHARE_MERGE]);
    renderChanges();

    expect(await screen.findByText(/database is locked/i)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Try again/ }));
    expect(await screen.findByText("mike")).toBeInTheDocument();
  });

  it("keeps the changes on screen when loading older ones fails, and retries that page", async () => {
    const page = Array.from({ length: 200 }, (_, i) =>
      ev(1000 - i, "run.privacy_sync", { ...SHARE_MERGE.message, username: `user${i}` }),
    );
    getEventLog
      .mockResolvedValueOnce(page)
      .mockRejectedValueOnce(new ApiError(500, "The database is locked."))
      .mockResolvedValueOnce([DRY_MERGE]);
    renderChanges();

    await userEvent.click(await screen.findByRole("button", { name: "Load older changes" }));
    expect(await screen.findByText(/database is locked/i)).toBeInTheDocument();
    expect(screen.getByText("user0")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: /Try again/ }));
    expect(await screen.findByText("jess")).toBeInTheDocument();
    expect(getEventLog).toHaveBeenLastCalledWith({ plexWrites: true, beforeId: 801, limit: 200 });
    expect(screen.queryByText(/database is locked/i)).toBeNull();
  });

  it("keeps the changes on screen when a refresh fails", async () => {
    getEventLog.mockResolvedValueOnce([SHARE_MERGE]).mockRejectedValue(new ApiError(502, "Bad gateway."));
    const queryClient = renderChanges();
    await screen.findByText("mike");

    await act(() => queryClient.refetchQueries());

    expect(await screen.findByText(/bad gateway/i)).toBeInTheDocument();
    expect(screen.getByText("mike")).toBeInTheDocument();
  });

  it("points at older changes from an empty filter only when there are some", async () => {
    getEventLog.mockResolvedValue([SHARE_MERGE]);
    renderChanges();
    await screen.findByText("mike");

    await userEvent.type(screen.getByRole("searchbox", { name: "Filter changes" }), "zzz");

    expect(screen.getByText("No changes match")).toBeInTheDocument();
    expect(screen.queryByText(/load older ones/i)).toBeNull();
  });

  it("pages back through older changes from the oldest one it holds", async () => {
    const page = Array.from({ length: 200 }, (_, i) =>
      ev(1000 - i, "run.privacy_sync", { ...SHARE_MERGE.message, username: `user${i}` }),
    );
    getEventLog.mockResolvedValueOnce(page).mockResolvedValueOnce([DRY_MERGE]);
    renderChanges();

    await userEvent.click(await screen.findByRole("button", { name: "Load older changes" }));

    await waitFor(() =>
      expect(getEventLog).toHaveBeenLastCalledWith({ plexWrites: true, beforeId: 801, limit: 200 }),
    );
    expect(await screen.findByText("jess")).toBeInTheDocument();
  });
});
