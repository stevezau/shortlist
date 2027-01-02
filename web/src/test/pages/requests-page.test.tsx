import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import { formatDate } from "@/lib/format";
import type { ArrStatus, AcquisitionClaim, RequestCandidate, RequestListParams, RequestPage, RequestSendResult, User } from "@/lib/types";
import { RequestsPage } from "@/pages/requests";
import { makeUser } from "@/test/support/user-fixtures";

const {
  listRequests,
  listRequestsPage,
  listRequestIds,
  sendRequests,
  rejectRequests,
  deleteRequests,
  restoreRequests,
  clearRequests,
  requestAgain,
  getSettings,
  getUsers,
  getArrStatus,
  listAcquisitionClaims,
  listCollections,
  releaseAcquisitionClaim,
} = vi.hoisted(() => ({
  // `listRequests` is the inbox's contents (what the tests seed). The page asks the server for one filtered
  // page at a time, so `serveInbox` below answers those requests from it. The two spies record the
  // parameters the page sent.
  listRequests: vi.fn(),
  listRequestsPage: vi.fn((_params: RequestListParams) => undefined),
  listRequestIds: vi.fn((_params: RequestListParams) => undefined),
  getUsers: vi.fn((): Promise<unknown[]> => Promise.resolve([])),
  sendRequests: vi.fn(
    (_ids: number[], _dryRun?: boolean): Promise<RequestSendResult> =>
      Promise.resolve({ sent: 1, dry_run: false, outcomes: [] }),
  ),
  rejectRequests: vi.fn((_ids: number[]) => Promise.resolve({ rejected: 1 })),
  deleteRequests: vi.fn((_ids: number[]) => Promise.resolve({ deleted: 1 })),
  restoreRequests: vi.fn((ids: number[]) =>
    Promise.resolve({ restored: ids.length }),
  ),
  clearRequests: vi.fn((ids: number[]) =>
    Promise.resolve({ cleared: ids.length }),
  ),
  requestAgain: vi.fn((id: number) => Promise.resolve({ id, status: "pending" })),
  getSettings: vi.fn((): Promise<Record<string, unknown>> =>
    Promise.resolve({ "requests.enabled": true }),
  ),
  getArrStatus: vi.fn((): Promise<ArrStatus> =>
    Promise.resolve({ statuses: {}, radarr: "off", sonarr: "off", overseerr: "off" }),
  ),
  listAcquisitionClaims: vi.fn(() => Promise.resolve({ items: [] as AcquisitionClaim[], next_offset: null })),
  listCollections: vi.fn((): Promise<unknown[]> => Promise.resolve([])),
  releaseAcquisitionClaim: vi.fn((_id: number, _token: string, _status: string) => Promise.resolve({ id: 1, status: "released" })),
}));

vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof ApiModule>()),
  api: {
    listRequestsPage: async (params: RequestListParams) => {
      listRequestsPage(params);
      return serveInbox(await listRequests(), params, await getUsers());
    },
    listRequestIds: async (params: RequestListParams) => {
      listRequestIds(params);
      const all = serveInbox(await listRequests(), { ...params, limit: 200, offset: 0 }, await getUsers());
      return all.ids;
    },
    sendRequests: (ids: number[], dryRun?: boolean) =>
      sendRequests(ids, dryRun),
    rejectRequests: (ids: number[]) => rejectRequests(ids),
    deleteRequests: (ids: number[]) => deleteRequests(ids),
    restoreRequests: (ids: number[]) => restoreRequests(ids),
    clearRequests: (ids: number[]) => clearRequests(ids),
    requestAgain: (id: number) => requestAgain(id),
    getSettings: () => getSettings(),
    getUsers: () => getUsers(),
    getArrStatus: () => getArrStatus(),
    listAcquisitionClaims: () => listAcquisitionClaims(),
    listCollections: () => listCollections(),
    releaseAcquisitionClaim: (id: number, token: string, status: string) => releaseAcquisitionClaim(id, token, status),
  },
}));

type Served = RequestPage & { ids: number[] };

/** A stand-in for the server's filtering, sorting, paging and facets, so the page can be driven by what it
 *  sends. The real thing is tested in `tests/integration/api/test_api_requests_inbox.py`. */
function serveInbox(
  rows: RequestCandidate[],
  params: RequestListParams,
  users: unknown[],
): Served {
  const names = new Map(
    (users as User[]).map((u) => [u.username, u.display_name ?? u.username]),
  );
  const q = (params.q ?? "").toLowerCase();
  const wantedBy = (params.wanted_by ?? []).filter(Boolean);
  const passes = (r: RequestCandidate, skip: string): boolean =>
    (skip === "media_type" || !params.media_type || r.media_type === params.media_type) &&
    (r.rating >= (params.min_rating ?? 0) && r.vote_count >= (params.min_votes ?? 0)) &&
    (skip === "language" || params.language === undefined || params.language === null || r.language === params.language) &&
    (skip === "wanted_by" || wantedBy.length === 0 || r.wanters.some((w) => wantedBy.includes(w))) &&
    (!q ||
      r.title.toLowerCase().includes(q) ||
      r.wanters.some((w) => w.toLowerCase().includes(q) || (names.get(w) ?? "").toLowerCase().includes(q)));
  const status = params.status ?? "pending";
  const inList = (r: RequestCandidate, list: string): boolean => {
    const onWatchlist = (r.watchlist ?? []).length > 0;
    if (list === "asked") return r.status === "pending" && onWatchlist;
    if (list === "suggested") return r.status === "suggested" || (r.status === "pending" && !onWatchlist);
    return r.status === list;
  };
  const onTab = rows.filter((r) => inList(r, status));
  const count = (list: string) => rows.filter((r) => inList(r, list) && passes(r, "")).length;
  const sort = params.sort ?? "recent";
  const matched = onTab
    .filter((r) => passes(r, ""))
    .sort((a, b) =>
      sort === "rating"
        ? b.rating - a.rating || b.demand - a.demand || b.id - a.id
        : sort === "demand"
          ? b.demand - a.demand || b.rating - a.rating || b.id - a.id
          : Date.parse(b.updated_at ?? "1970-01-01") - Date.parse(a.updated_at ?? "1970-01-01") || b.id - a.id,
    );
  const tally = (keys: string[]) => {
    const out = new Map<string, number>();
    for (const k of keys) out.set(k, (out.get(k) ?? 0) + 1);
    return out;
  };
  const offset = params.offset ?? 0;
  const limit = params.limit ?? 100;
  const media = tally(onTab.filter((r) => passes(r, "media_type")).map((r) => r.media_type));
  return {
    items: matched.slice(offset, offset + limit),
    ids: matched.map((r) => r.id),
    total: matched.length,
    counts: {
      pending: count("pending"),
      asked: count("asked"),
      suggested: count("suggested"),
      sent: count("sent"),
      rejected: count("rejected"),
      needs_you: count("pending"),
    },
    languages: [...tally(onTab.filter((r) => passes(r, "language")).map((r) => r.language)).entries()].map(
      ([code, n]) => ({ code, count: n }),
    ),
    people: [
      ...tally(onTab.filter((r) => passes(r, "wanted_by")).flatMap((r) => [...new Set(r.wanters)])).entries(),
    ].map(([username, n]) => ({ username, count: n })),
    media: { movie: media.get("movie") ?? 0, show: media.get("show") ?? 0 },
  };
}

/** A users-list row, for the username → display-name resolution the inbox does client-side. */
function person(username: string, displayName: string): User {
  return makeUser({ id: username.length, username, slug: username, display_name: displayName });
}

function candidate(
  overrides: Partial<RequestCandidate> = {},
): RequestCandidate {
  return {
    id: 1,
    tmdb_id: 100,
    media_type: "movie",
    title: "Dune: Part Two",
    year: 2024,
    imdb_id: "",
    language: "",
    poster_path: "",
    overview: "",
    rating: 8.3,
    vote_count: 5000,
    demand: 4,
    tags: [],
    wanters: [],
    why: [],
    status: "pending",
    detail: "",
    held_by: "",
    waiting_reason: "",
    excluded: false,
    arr_slug: null,
    updated_at: null,
    sent_via: null,
    ...overrides,
  };
}

function renderPage(initialEntry = "/requests") {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[initialEntry]}>
        <RequestsPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

/** Pick someone in the "Wanted by" box.
 *
 * It was a row of buttons, one per person; with forty sharers that was a wall, so it is now a search
 * box with a list. Tests go through the same two steps a person does: open the box, click the name.
 */
async function pickPerson(name: string) {
  await userEvent.click(screen.getByRole("combobox", { name: /who wanted them/i }));
  await userEvent.click(
    await screen.findByRole("option", { name: new RegExp(`^${name},`) }),
  );
}

/** Open the Filters panel, where the rating and vote floors live. Idempotent: a panel already open
 *  (a filter is set) stays open. */
async function openFilters() {
  const button = screen.getByRole("button", { name: /^Filters/ });
  if (button.getAttribute("aria-expanded") !== "true") await userEvent.click(button);
}

/** The bulk toolbar, which acts on the ticked rows. Every action name it carries — Send, Delete,
 *  Reject — also appears on each card's own button group, so an unscoped `getByRole("button", …)`
 *  is ambiguous the moment a second title is on screen. Scope to the group that is under test. */
function toolbar() {
  return within(
    screen.getByRole("group", { name: "Actions for the selected titles" }),
  );
}

/** The action group on one card, which acts on that title alone. */
function rowActions(title: string) {
  const group = screen.getByRole("group", { name: `Actions for ${title}` });
  const menu = group.querySelector("details");
  if (menu) menu.open = true;
  return within(group);
}

/** A title's votes, story, reasons and links sit behind its chevron. */
async function openDetails(title: string) {
  await userEvent.click(screen.getByRole("button", { name: `Details for ${title}` }));
}

// Puts every mock back to the implementation given to `vi.fn` and drops unused `Once` answers, so an
// override never outlives its test, whether or not the test passed.
beforeEach(() => {
  vi.resetAllMocks();
});

describe("RequestsPage", () => {
  it("lists the sends it could not confirm and allows a retry after destination review", async () => {
    listRequests.mockResolvedValue([]);
    listAcquisitionClaims.mockResolvedValue({
      items: [
        { id: 1, candidate_id: 10, origin: "manual", title: "Unknown send", tmdb_id: 10, media_type: "movie", destination: "Radarr", status: "outcome_unknown", created_at: "2026-10-05T00:00:00+00:00", external_started_at: null, finished_at: null, review_token: "a".repeat(64) },
      ],
      next_offset: null,
    });
    renderPage();
    expect(await screen.findByText("Sends we couldn\u2019t confirm")).toBeTruthy();
    expect(screen.getByText("Check whether each title arrived in Radarr, Sonarr or Overseerr, and allow a retry only if it didn\u2019t.")).toBeTruthy();
    expect(screen.getAllByRole("button", { name: "Allow retry" })).toHaveLength(1);
    await userEvent.click(screen.getByRole("button", { name: "Allow retry" }));
    await waitFor(() => expect(releaseAcquisitionClaim).toHaveBeenCalledWith(1, "a".repeat(64), "outcome_unknown"));
  });

  it("renders nothing when no send is waiting on the owner", async () => {
    listRequests.mockResolvedValue([]);
    renderPage();
    expect(await screen.findByText(/Nothing waiting/i)).toBeTruthy();
    await waitFor(() => expect(listAcquisitionClaims).toHaveBeenCalled());
    await listAcquisitionClaims.mock.results[0]?.value;
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(screen.queryByText("Sends we couldn\u2019t confirm")).toBeNull();
  });

  it("shows an empty state when nothing has ever been queued", async () => {
    listRequests.mockResolvedValue([]);
    renderPage();
    expect(await screen.findByText(/Nothing waiting/i)).toBeTruthy();
  });

  it("says a waiting movie was held by the owner's request filter, and how to send it anyway", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "BTS: Permission to Dance on Stage", held_by: "tag “concert film”" }),
      candidate({ id: 2, title: "A drama", detail: "wanted by fewer than 4 people, your minimum for automatic sending" }),
    ]);
    renderPage();
    expect(await screen.findByText("BTS: Permission to Dance on Stage")).toBeTruthy();
    expect(screen.getAllByText(/Held by your request filter \(tag “concert film”\)/)).toHaveLength(1);
    expect(screen.getByText(/Send it yourself if you want it/i)).toBeTruthy();
  });

  it("reads a note an older version stored in today's words, and keeps it off the title's line", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "A drama", detail: "demand below auto_min_demand (4)" }),
      candidate({ id: 2, title: "A comedy", detail: "rating below auto_min_rating (7.5)" }),
    ]);
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: "Details for A drama" }));
    await userEvent.click(screen.getByRole("button", { name: "Details for A comedy" }));
    expect(screen.getByText("Last recorded reason: wanted by fewer than 4 people, your minimum for automatic sending")).toBeTruthy();
    expect(screen.getByText("Last recorded reason: rated below 7.5, your minimum for automatic sending")).toBeTruthy();
    expect(screen.queryByText(/auto_min_/)).toBeNull();
  });

  it("warns when a waiting title is on the arr's exclusion list, naming the right app", async () => {
    listRequests.mockResolvedValue([
      candidate({
        id: 1,
        title: "Amazing Digital Circus",
        media_type: "show",
        excluded: true,
      }),
    ]);
    renderPage();
    expect(await screen.findByText("Amazing Digital Circus")).toBeTruthy();
    expect(
      // "fetch", not "add": Radarr adds, Overseerr fetches, and the sentence is shared.
      screen.getByText(/Sonarr was told never to fetch this again/i),
    ).toBeTruthy();
    // The Arr's own word for it stays, so the owner can find the setting there.
    expect(screen.getByText(/import exclusion/i)).toBeTruthy();
  });

  it("shows a distinct 'off' empty state when requests are disabled", async () => {
    listRequests.mockResolvedValue([]);
    getSettings.mockResolvedValue({ "requests.enabled": false });
    renderPage();
    // Never implies auto-send is running; points the owner at Settings to turn it on.
    expect(await screen.findByText(/Requests are off/i)).toBeTruthy();
    expect(screen.getByText(/Go to Settings . Requests/i)).toBeTruthy();
  });

  it("files a sent title under the Sonarr/Radarr send log with its outcome and when", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Dune: Part Two", status: "pending" }),
      candidate({
        id: 2,
        tmdb_id: 200,
        title: "Shogun",
        media_type: "show",
        status: "sent",
        detail: "added to Sonarr",
        updated_at: "2026-07-17T03:31:00Z",
      }),
    ]);
    renderPage();
    // The inbox opens on Waiting; the sent title lives behind the "Sent" tab (labelled with its count).
    expect(await screen.findByText("Dune: Part Two")).toBeTruthy();
    expect(screen.queryByText("Shogun")).toBeNull();
    await userEvent.click(screen.getByRole("tab", { name: "Sent (1)" }));
    expect(screen.getByText("Shogun")).toBeTruthy();
    await openDetails("Shogun");
    // The log is its own section, and each entry carries the app's answer (the outcome).
    expect(
      screen.getByRole("heading", { name: "Sent to Radarr & Sonarr" }),
    ).toBeTruthy();
    expect(screen.getByText(/added to Sonarr/i)).toBeTruthy();
    expect(screen.getByText(`Sent ${formatDate("2026-07-17T03:31:00Z")}`)).toBeTruthy();
  });

  it("clears a sent title from the send log (hides it, doesn't un-send)", async () => {
    listRequests.mockResolvedValue([
      candidate({
        id: 2,
        tmdb_id: 200,
        title: "Shogun",
        media_type: "show",
        status: "sent",
      }),
    ]);
    renderPage();
    await userEvent.click(
      await screen.findByRole("tab", { name: "Sent (1)" }),
    );
    await userEvent.click(screen.getByRole("button", { name: /^Clear$/i }));
    await waitFor(() => expect(clearRequests).toHaveBeenCalledWith([2]));
  });

  it("puts a sent title back on the list only after the owner confirms", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 2, tmdb_id: 200, title: "Shogun", media_type: "show", status: "sent" }),
    ]);
    renderPage();
    await userEvent.click(await screen.findByRole("tab", { name: "Sent (1)" }));

    await userEvent.click(screen.getByRole("button", { name: "Request again" }));
    const dialog = await screen.findByRole("dialog", { name: "Request Shogun again?" });
    expect(requestAgain).not.toHaveBeenCalled();
    expect(within(dialog).getByText(/goes back on the list/)).toBeInTheDocument();

    await userEvent.click(within(dialog).getByRole("button", { name: "Put it back" }));
    await waitFor(() => expect(requestAgain).toHaveBeenCalledWith(2));
  });

  it("does not call the server when the owner cancels Request again", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 2, tmdb_id: 200, title: "Shogun", media_type: "show", status: "sent" }),
    ]);
    renderPage();
    await userEvent.click(await screen.findByRole("tab", { name: "Sent (1)" }));
    await userEvent.click(screen.getByRole("button", { name: "Request again" }));
    const dialog = await screen.findByRole("dialog", { name: "Request Shogun again?" });

    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(requestAgain).not.toHaveBeenCalled();
  });

  it("deep-links a sent show straight to its Sonarr series page via the captured slug", async () => {
    // Sonarr has no id-based URL, so the direct link needs the titleSlug captured at send time.
    getSettings.mockResolvedValueOnce({
      "requests.enabled": true,
      "requests.sonarr.url": "https://sonarr.example.com",
    });
    listRequests.mockResolvedValue([
      candidate({
        id: 2,
        tmdb_id: 200,
        title: "Shogun",
        media_type: "show",
        status: "sent",
        sent_via: "sonarr",
        arr_slug: "shogun",
      }),
    ]);
    renderPage();
    await userEvent.click(
      await screen.findByRole("tab", { name: "Sent (1)" }),
    );
    await openDetails("Shogun");
    const open = screen.getByRole("link", { name: /Open in Sonarr/i });
    expect((open as HTMLAnchorElement).href).toBe(
      "https://sonarr.example.com/series/shogun",
    );
  });

  it("falls back to the Sonarr home for a legacy sent show with no captured slug", async () => {
    getSettings.mockResolvedValueOnce({
      "requests.enabled": true,
      "requests.sonarr.url": "https://sonarr.example.com",
    });
    listRequests.mockResolvedValue([
      candidate({
        id: 2,
        tmdb_id: 200,
        title: "Shogun",
        media_type: "show",
        status: "sent",
        sent_via: "sonarr",
        arr_slug: null, // sent before slugs were recorded — no dead /series/ link
      }),
    ]);
    renderPage();
    await userEvent.click(
      await screen.findByRole("tab", { name: "Sent (1)" }),
    );
    await openDetails("Shogun");
    const open = screen.getByRole("link", { name: /Open in Sonarr/i });
    expect((open as HTMLAnchorElement).href).toBe("https://sonarr.example.com/");
  });

  it("deep-links a sent movie to its Radarr page (slug when captured, else TMDB id)", async () => {
    getSettings.mockResolvedValueOnce({
      "requests.enabled": true,
      "requests.radarr.url": "https://radarr.example.com",
    });
    listRequests.mockResolvedValue([
      candidate({
        id: 1,
        tmdb_id: 603,
        title: "The Matrix",
        media_type: "movie",
        status: "sent",
        sent_via: "radarr",
        arr_slug: "the-matrix-603",
      }),
    ]);
    renderPage();
    await userEvent.click(
      await screen.findByRole("tab", { name: "Sent (1)" }),
    );
    await openDetails("The Matrix");
    const open = screen.getByRole("link", { name: /Open in Radarr/i });
    expect((open as HTMLAnchorElement).href).toBe(
      "https://radarr.example.com/movie/the-matrix-603",
    );
  });

  it.each([
    {
      name: "a movie with no captured slug to its Radarr page by TMDB id",
      settings: { "requests.radarr.url": "https://radarr.example.com" },
      media_type: "movie" as const,
      sent_via: "radarr" as const,
      link: "Open in Radarr",
      href: "https://radarr.example.com/movie/603",
    },
    {
      name: "an Overseerr movie to its page by TMDB id",
      settings: { "requests.target": "overseerr", "requests.overseerr.url": "https://overseerr.example.com" },
      media_type: "movie" as const,
      sent_via: "overseerr" as const,
      link: "Open in Overseerr",
      href: "https://overseerr.example.com/movie/603",
    },
    {
      name: "an Overseerr show to its TV page by TMDB id",
      settings: { "requests.target": "overseerr", "requests.overseerr.url": "https://overseerr.example.com" },
      media_type: "show" as const,
      sent_via: "overseerr" as const,
      link: "Open in Overseerr",
      href: "https://overseerr.example.com/tv/603",
    },
  ])("deep-links $name", async ({ settings, media_type, sent_via, link, href }) => {
    getSettings.mockResolvedValue({ "requests.enabled": true, ...settings });
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 603, title: "Sent One", media_type, status: "sent", sent_via, arr_slug: null }),
    ]);
    renderPage();
    await userEvent.click(await screen.findByRole("tab", { name: "Sent (1)" }));
    await openDetails("Sent One");

    expect(await screen.findByRole("link", { name: link })).toHaveAttribute("href", href);
  });

  it("says a title the app holds but is not looking for is not monitored", async () => {
    listRequests.mockResolvedValue([candidate({ id: 1, title: "Dune" })]);
    getArrStatus.mockResolvedValue({ statuses: { "1": "unmonitored" }, radarr: "ok", sonarr: "off", overseerr: "off" });
    renderPage();

    expect(await screen.findByText("Not monitored")).toBeTruthy();
  });

  it("shows the send log on the Sent tab with a findable empty state before the first send", async () => {
    // The Sent tab is always offered so the log is reachable before anything's gone out — it
    // explains itself ("Nothing sent yet") rather than looking broken or missing.
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Dune: Part Two", status: "pending" }),
    ]);
    renderPage();
    await screen.findByText("Dune: Part Two");
    await userEvent.click(screen.getByRole("tab", { name: "Sent" }));
    expect(
      screen.getByRole("heading", { name: "Sent to Radarr & Sonarr" }),
    ).toBeTruthy();
    expect(screen.getByText(/Nothing sent yet/i)).toBeTruthy();
  });

  it("opens straight on the send log when deep-linked with ?tab=sent", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Dune: Part Two", status: "pending" }),
      candidate({
        id: 2,
        tmdb_id: 200,
        title: "Shogun",
        status: "sent",
        detail: "added to Sonarr",
      }),
    ]);
    renderPage("/requests?tab=sent");
    // The dashboard's "View the full send log" lands here; the sent title is visible without a click.
    expect(await screen.findByText("Shogun")).toBeTruthy();
    expect(screen.queryByText("Dune: Part Two")).toBeNull();
  });

  it("opens on the Rejected tab when deep-linked (accepting the legacy ?tab=dismissed alias)", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Dune: Part Two", status: "pending" }),
      candidate({
        id: 2,
        tmdb_id: 200,
        title: "Old Reject",
        status: "rejected",
      }),
    ]);
    // `?tab=dismissed` is the old name; it must still land on the renamed Rejected tab.
    renderPage("/requests?tab=dismissed");
    expect(await screen.findByText("Old Reject")).toBeTruthy();
    expect(screen.queryByText("Dune: Part Two")).toBeNull();
    expect(screen.getByRole("tab", { name: "Rejected (1)" })).toBeTruthy();
  });

  it("falls back to Waiting when the deep-linked tab has no items to show", async () => {
    // The Rejected tab isn't even offered when nothing's rejected, so a stale `?tab=rejected`
    // link must land on Waiting rather than a blank view — the same guard that self-heals when a
    // selected tab's items age out.
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Dune: Part Two", status: "pending" }),
    ]);
    renderPage("/requests?tab=rejected");
    expect(await screen.findByText("Dune: Part Two")).toBeTruthy();
    expect(screen.queryByRole("tab", { name: /^Rejected/ })).toBeNull();
  });

  it("splits the waiting queue by library (Movies / Shows) when both are present", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Dune", media_type: "movie" }),
      candidate({ id: 2, tmdb_id: 200, title: "Shogun", media_type: "show" }),
    ]);
    renderPage();
    await screen.findByText("Dune");
    expect(screen.getByText("Shogun")).toBeTruthy();
    // The media filter appears (with per-type counts) because the queue mixes both.
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Filter by type" }), "movie");
    expect(screen.getByText("Dune")).toBeTruthy();
    expect(screen.queryByText("Shogun")).toBeNull();
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Filter by type" }), "show");
    expect(screen.getByText("Shogun")).toBeTruthy();
    expect(screen.queryByText("Dune")).toBeNull();
  });

  it("re-orders the waiting queue by rating when 'Top rated' is chosen", async () => {
    // Default sort is Recent (newest id first), so [Low(id 2), High(id 1)]; 'Top rated' flips it.
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 100, title: "High Rated", rating: 9.1 }),
      candidate({ id: 2, tmdb_id: 200, title: "Low Rated", rating: 5.2 }),
    ]);
    renderPage();
    await screen.findByText("High Rated");
    await userEvent.selectOptions(screen.getByLabelText("Sort"), "Top rated");
    const high = screen.getByText("High Rated");
    const low = screen.getByText("Low Rated");
    // High is rendered before Low once sorted by rating.
    expect(
      high.compareDocumentPosition(low) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });

  it("shows the poster from TMDB's image CDN, and a placeholder when there is none", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Has Art", poster_path: "/abc.jpg" }),
      candidate({ id: 2, tmdb_id: 200, title: "No Art", poster_path: "" }),
    ]);
    renderPage();
    await screen.findByText("Has Art");

    // Built from the stored PATH — the host and size bucket are the UI's call, not the database's.
    const posters = Array.from(document.querySelectorAll("img"));
    expect(posters).toHaveLength(1); // only the title that has artwork
    const [poster] = posters;
    expect(poster?.getAttribute("src")).toBe(
      "https://image.tmdb.org/t/p/w154/abc.jpg",
    );
    // Off-screen posters must not be fetched on load — a 40-title inbox would be megabytes.
    expect(poster?.getAttribute("loading")).toBe("lazy");
    // Decorative: the title sits beside it as real text, so it must not be announced twice.
    expect(poster?.getAttribute("alt")).toBe("");
    // The art-less title still renders (a placeholder tile), rather than vanishing or breaking.
    expect(screen.getByText("No Art")).toBeTruthy();
  });

  it("falls back to the placeholder when the poster fails to load", async () => {
    // TMDB's CDN is a third-party host: a restrictive network or an ad-blocker fails the request
    // long after the path looked valid. That must not leave a broken-image icon in every row.
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Has Art", poster_path: "/abc.jpg" }),
    ]);
    renderPage();
    await screen.findByText("Has Art");

    const poster = document.querySelector("img");
    expect(poster).toBeTruthy();
    fireEvent.error(poster as HTMLImageElement);
    await waitFor(() => expect(document.querySelector("img")).toBeNull());
    expect(screen.getByText("Has Art")).toBeTruthy(); // the row itself survives
  });

  it("says the filters emptied the queue rather than showing a blank list", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 100, title: "Middling", rating: 5.2 }),
      candidate({ id: 2, tmdb_id: 200, title: "Also Middling", rating: 5.4 }),
    ]);
    renderPage();
    await screen.findByText("Middling");
    await openFilters();
    await userEvent.selectOptions(screen.getByLabelText("Rating"), "9+");
    expect(screen.queryByText("Middling")).toBeNull();
    // Not a blank panel: it says how many are waiting and how to get them back.
    expect(
      screen.getByText(/No waiting title clears these filters/i),
    ).toBeTruthy();
    // ...and one click restores them.
    await userEvent.click(
      screen.getByRole("button", { name: "Clear filters" }),
    );
    expect(screen.getByText("Middling")).toBeTruthy();
  });

  it("sends the picked names to the server and counts them from its answer", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 100, title: "Sarah Pick", wanters: ["Sarah"] }),
      candidate({ id: 2, tmdb_id: 200, title: "Mike Pick", wanters: ["Mike"] }),
      candidate({ id: 3, tmdb_id: 300, title: "Both Pick", wanters: ["Sarah", "Mike"] }),
    ]);
    renderPage();
    await screen.findByText("Sarah Pick");
    await pickPerson("Sarah");

    await waitFor(() => expect(screen.queryByText("Mike Pick")).toBeNull());
    expect(listRequestsPage).toHaveBeenLastCalledWith(
      expect.objectContaining({ wanted_by: ["Sarah"], status: "pending", offset: 0 }),
    );
    // Her chip is counted by the server over the whole tab.
    expect(screen.getByText("Sarah (2)")).toBeTruthy();
  });

  it("opens on the first hundred titles and moves between pages with Next and Previous", async () => {
    listRequests.mockResolvedValue(
      Array.from({ length: 230 }, (_, i) =>
        candidate({ id: i + 1, tmdb_id: i + 1, title: `Title ${String(i + 1).padStart(3, "0")}` }),
      ),
    );
    renderPage();
    await screen.findByText("1 to 100 of 230");
    expect(listRequestsPage).toHaveBeenLastCalledWith(expect.objectContaining({ limit: 100, offset: 0 }));
    expect(screen.getByRole("button", { name: "Previous" })).toBeDisabled();

    await userEvent.click(screen.getByRole("button", { name: "Next" }));
    await screen.findByText("101 to 200 of 230");
    expect(listRequestsPage).toHaveBeenLastCalledWith(expect.objectContaining({ limit: 100, offset: 100 }));

    await userEvent.click(screen.getByRole("button", { name: "Next" }));
    await screen.findByText("201 to 230 of 230");
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();

    await userEvent.click(screen.getByRole("button", { name: "Previous" }));
    await screen.findByText("101 to 200 of 230");
    expect(listRequestsPage).toHaveBeenLastCalledWith(expect.objectContaining({ offset: 100 }));
  });

  it("goes back to the first page when the page size changes, and remembers the size", async () => {
    localStorage.removeItem("shortlist.requests.page-size");
    listRequests.mockResolvedValue(
      Array.from({ length: 120 }, (_, i) => candidate({ id: i + 1, tmdb_id: i + 1, title: `Title ${i + 1}` })),
    );
    renderPage();
    await screen.findByText("1 to 100 of 120");
    await userEvent.click(screen.getByRole("button", { name: "Next" }));
    await screen.findByText("101 to 120 of 120");

    await userEvent.selectOptions(screen.getByLabelText("Per page"), "25");

    await screen.findByText("1 to 25 of 120");
    expect(listRequestsPage).toHaveBeenLastCalledWith(expect.objectContaining({ limit: 25, offset: 0 }));
    expect(localStorage.getItem("shortlist.requests.page-size")).toBe("25");
  });

  it("opens with the page size chosen last time", async () => {
    localStorage.setItem("shortlist.requests.page-size", "10");
    listRequests.mockResolvedValue(
      Array.from({ length: 30 }, (_, i) => candidate({ id: i + 1, tmdb_id: i + 1, title: `Title ${i + 1}` })),
    );
    renderPage();

    await screen.findByText("1 to 10 of 30");
    expect(listRequestsPage).toHaveBeenLastCalledWith(expect.objectContaining({ limit: 10 }));
    localStorage.removeItem("shortlist.requests.page-size");
  });

  it("shows no pager while everything fits on the smallest page", async () => {
    listRequests.mockResolvedValue([candidate({ id: 1, title: "Dune" })]);
    renderPage();
    await screen.findByText("Dune");

    expect(screen.queryByRole("navigation", { name: "Pages" })).toBeNull();
  });

  it("goes back to the first page when a filter changes", async () => {
    listRequests.mockResolvedValue(
      Array.from({ length: 150 }, (_, i) =>
        candidate({ id: i + 1, tmdb_id: i + 1, title: `Title ${i + 1}`, language: i % 2 ? "ko" : "en" }),
      ),
    );
    renderPage();
    await screen.findByText("1 to 100 of 150");
    await userEvent.click(screen.getByRole("button", { name: "Next" }));
    await screen.findByText("101 to 150 of 150");

    await userEvent.selectOptions(screen.getByLabelText("Sort"), "Top rated");

    await screen.findByText("1 to 100 of 150");
    expect(listRequestsPage).toHaveBeenLastCalledWith(
      expect.objectContaining({ sort: "rating", offset: 0 }),
    );
  });

  it("asks for the Sent tab itself, so a long Waiting queue cannot hide it", async () => {
    listRequests.mockResolvedValue([
      ...Array.from({ length: 1539 }, (_, i) => candidate({ id: i + 1, tmdb_id: i + 1, title: `Waiting ${i + 1}` })),
      candidate({ id: 5000, tmdb_id: 5000, title: "Already Sent", status: "sent" }),
      candidate({ id: 5001, tmdb_id: 5001, title: "Turned Down", status: "rejected" }),
    ]);
    renderPage();
    await screen.findByRole("tab", { name: "Sent (1)" });
    expect(screen.getByRole("tab", { name: "Waiting (1,539)" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Rejected (1)" })).toBeTruthy();

    await userEvent.click(screen.getByRole("tab", { name: "Sent (1)" }));

    expect(await screen.findByText("Already Sent")).toBeTruthy();
    expect(listRequestsPage).toHaveBeenLastCalledWith(expect.objectContaining({ status: "sent" }));
  });

  it("sends the search and the filters as query parameters", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 1, title: "Dune", language: "en", media_type: "movie", rating: 8.5 }),
      candidate({ id: 2, tmdb_id: 2, title: "Shogun", language: "ja", media_type: "show", rating: 8.9 }),
      candidate({ id: 3, tmdb_id: 3, title: "Akira", language: "ja", media_type: "movie", rating: 8.2 }),
    ]);
    renderPage();
    await screen.findByText("Dune");
    await openFilters();
    await userEvent.selectOptions(screen.getByLabelText("Rating"), "8+");
    await userEvent.selectOptions(screen.getByLabelText("Votes"), "1k+");
    await userEvent.selectOptions(screen.getByLabelText("Language"), "Japanese");
    await userEvent.selectOptions(screen.getByLabelText("Filter by type"), "Shows (1)");
    await userEvent.type(screen.getByRole("combobox", { name: /who wanted them/i }), "sho");

    await waitFor(() =>
      expect(listRequestsPage).toHaveBeenLastCalledWith(
        expect.objectContaining({
          status: "pending",
          min_rating: 8,
          min_votes: 1000,
          language: "ja",
          media_type: "show",
          q: "sho",
        }),
      ),
    );
  });

  it("asks for titles with no recorded language with an empty language", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 1, title: "Dune", language: "en" }),
      candidate({ id: 2, tmdb_id: 2, title: "Legacy Title", language: "" }),
    ]);
    renderPage();
    await screen.findByText("Dune");
    await openFilters();
    await userEvent.selectOptions(screen.getByLabelText("Language"), "Unknown");

    await waitFor(() => expect(listRequestsPage).toHaveBeenLastCalledWith(expect.objectContaining({ language: "" })));
  });

  it("waits for typing to pause before it asks the server", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 1, title: "Dune" }),
      candidate({ id: 2, tmdb_id: 2, title: "Arrival" }),
    ]);
    renderPage();
    await screen.findByText("Dune");
    listRequestsPage.mockClear();

    const search = screen.getByRole("combobox", { name: /who wanted them/i });
    // Fake timers, so a slow runner cannot put a real pause between two letters.
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    try {
      for (const typed of ["a", "ar", "arr", "arri"]) fireEvent.change(search, { target: { value: typed } });
      await act(() => vi.advanceTimersByTimeAsync(299));
      expect(listRequestsPage).not.toHaveBeenCalled();
      await act(() => vi.advanceTimersByTimeAsync(1));
    } finally {
      vi.useRealTimers();
    }

    await waitFor(() => expect(listRequestsPage).toHaveBeenCalled());
    // One request for the finished word, not one per letter.
    expect(listRequestsPage).toHaveBeenCalledTimes(1);
    expect(listRequestsPage).toHaveBeenLastCalledWith(expect.objectContaining({ q: "arri" }));
  });

  it("selects every title the filters match across pages, then acts on them 1000 ids at a time", async () => {
    listRequests.mockResolvedValue(
      Array.from({ length: 2300 }, (_, i) => candidate({ id: i + 1, tmdb_id: i + 1, title: `Title ${i + 1}` })),
    );
    renderPage();
    await screen.findByText("1 to 100 of 2,300");
    await userEvent.click(screen.getByRole("checkbox", { name: /^2,300 waiting/ }));
    expect(toolbar().getByText("100 selected")).toBeTruthy();

    await userEvent.click(screen.getByRole("button", { name: "Select all 2,300 titles" }));

    expect(await toolbar().findByText("2,300 selected")).toBeTruthy();
    expect(screen.getByText("All 2,300 titles are selected.")).toBeTruthy();
    expect(listRequestIds).toHaveBeenCalledWith(expect.objectContaining({ status: "pending" }));

    await userEvent.click(toolbar().getByRole("button", { name: /^Reject/ }));

    await waitFor(() => expect(rejectRequests).toHaveBeenCalledTimes(3));
    const sizes = rejectRequests.mock.calls.map(([ids]) => ids.length);
    expect(sizes).toEqual([1000, 1000, 300]);
    const everyId = rejectRequests.mock.calls.flatMap(([ids]) => ids);
    expect(new Set(everyId).size).toBe(2300);
  });

  it("offers to select every page only once the whole page is ticked, and clears the selection on a filter change", async () => {
    listRequests.mockResolvedValue(
      Array.from({ length: 150 }, (_, i) => candidate({ id: i + 1, tmdb_id: i + 1, title: `Title ${i + 1}` })),
    );
    renderPage();
    await screen.findByText("1 to 100 of 150");
    expect(screen.queryByRole("button", { name: /^Select all 150/ })).toBeNull();

    await userEvent.click(screen.getByRole("checkbox", { name: /^150 waiting/ }));
    expect(screen.getByRole("button", { name: "Select all 150 titles" })).toBeTruthy();

    await userEvent.selectOptions(screen.getByLabelText("Sort"), "Top rated");
    await screen.findByText("1 to 100 of 150");
    expect(screen.queryByRole("group", { name: "Actions for the selected titles" })).toBeTruthy();
    expect(screen.queryByText(/100 selected/)).toBeNull();
  });

  it.each([2, 30])("says safe mode sent nothing when sending %i titles comes back as a preview", async (count) => {
    listRequests.mockResolvedValue(
      Array.from({ length: count }, (_, i) => candidate({ id: i + 1, tmdb_id: i + 1, title: `Title ${i + 1}` })),
    );
    sendRequests.mockResolvedValue({ sent: 0, dry_run: true, outcomes: [] });
    renderPage();
    await screen.findByText("Title 1");
    await userEvent.click(screen.getByRole("checkbox", { name: new RegExp(`^${count} waiting`) }));

    await userEvent.click(toolbar().getByRole("button", { name: new RegExp(`^Send ${count}`) }));
    // More than 25 go in batches, behind a confirmation.
    if (count > 25) {
      await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: `Send ${count}` }));
    }

    expect(await screen.findByText("Safe mode is on, so nothing was sent.")).toBeTruthy();
  });

  it("asks before sending more than 25 titles, then sends them 25 at a time with progress", async () => {
    listRequests.mockResolvedValue(
      Array.from({ length: 60 }, (_, i) => candidate({ id: i + 1, tmdb_id: i + 1, title: `Title ${i + 1}` })),
    );
    let release: () => void = () => undefined;
    sendRequests.mockImplementation((ids: number[]) =>
      new Promise((resolve) => {
        release = () => resolve({ sent: ids.length, dry_run: false, outcomes: [] });
      }),
    );
    renderPage();
    await screen.findByText("Title 1");
    await userEvent.click(screen.getByRole("checkbox", { name: /^60 waiting/ }));

    await userEvent.click(toolbar().getByRole("button", { name: /^Send 60/ }));

    // Nothing is sent until the owner agrees.
    expect(sendRequests).not.toHaveBeenCalled();
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Send 60 titles?")).toBeTruthy();
    await userEvent.click(within(dialog).getByRole("button", { name: "Send 60" }));

    await waitFor(() => expect(sendRequests).toHaveBeenCalledTimes(1));
    expect(sendRequests.mock.calls[0]?.[0]).toHaveLength(25);
    expect(await screen.findByText("0 of 60 done, 0 sent.")).toBeTruthy();
    release();
    expect(await screen.findByText("25 of 60 done, 25 sent.")).toBeTruthy();
    await waitFor(() => expect(sendRequests).toHaveBeenCalledTimes(2));
    release();
    await screen.findByText("50 of 60 done, 50 sent.");
    await waitFor(() => expect(sendRequests).toHaveBeenCalledTimes(3));
    expect(sendRequests.mock.calls[2]?.[0]).toHaveLength(10);
    release();
    await waitFor(() => expect(screen.queryByRole("button", { name: "Stop" })).toBeNull());
    expect(screen.getByText("60 of 60 done, 60 sent.")).toBeTruthy();
    const everyId = sendRequests.mock.calls.flatMap(([ids]) => ids);
    expect(new Set(everyId).size).toBe(60);
  });

  it("stops after the batch in flight when Stop is pressed, leaving the rest waiting", async () => {
    listRequests.mockResolvedValue(
      Array.from({ length: 60 }, (_, i) => candidate({ id: i + 1, tmdb_id: i + 1, title: `Title ${i + 1}` })),
    );
    let release: () => void = () => undefined;
    sendRequests.mockImplementation((ids: number[]) =>
      new Promise((resolve) => {
        release = () => resolve({ sent: ids.length, dry_run: false, outcomes: [] });
      }),
    );
    renderPage();
    await screen.findByText("Title 1");
    await userEvent.click(screen.getByRole("checkbox", { name: /^60 waiting/ }));
    await userEvent.click(toolbar().getByRole("button", { name: /^Send 60/ }));
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Send 60" }));
    await waitFor(() => expect(sendRequests).toHaveBeenCalledTimes(1));

    await userEvent.click(await screen.findByRole("button", { name: "Stop" }));
    release();

    expect(await screen.findByText(/Stopped\. 25 of 60 done, 25 sent\./)).toBeTruthy();
    expect(sendRequests).toHaveBeenCalledTimes(1);
  });

  it("keeps going past a title the server skipped, and counts only the titles sent", async () => {
    listRequests.mockResolvedValue(
      Array.from({ length: 60 }, (_, i) => candidate({ id: i + 1, tmdb_id: i + 1, title: `Title ${i + 1}` })),
    );
    sendRequests.mockImplementation((ids: number[]) =>
      Promise.resolve({
        sent: ids.length - 1,
        dry_run: false,
        outcomes: [{ id: ids[0] ?? 0, title: "Held", status: "skipped_claimed", detail: "A previous send is unfinished." }],
      }),
    );
    renderPage();
    await screen.findByText("Title 1");
    await userEvent.click(screen.getByRole("checkbox", { name: /^60 waiting/ }));
    await userEvent.click(toolbar().getByRole("button", { name: /^Send 60/ }));
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Send 60" }));

    expect(await screen.findByText("60 of 60 done, 57 sent.")).toBeTruthy();
    expect(sendRequests).toHaveBeenCalledTimes(3);
  });

  it("names each title the server skipped after a batched send, with the reason", async () => {
    listRequests.mockResolvedValue(
      Array.from({ length: 60 }, (_, i) => candidate({ id: i + 1, tmdb_id: i + 1, title: `Title ${i + 1}` })),
    );
    sendRequests.mockImplementation((ids: number[]) =>
      Promise.resolve({
        sent: ids.length - 1,
        dry_run: false,
        outcomes: [
          { id: ids[0] ?? 0, title: `Held ${ids[0]}`, status: "skipped_claimed", detail: "A send of this title is still running." },
        ],
      }),
    );
    renderPage();
    await screen.findByText("Title 1");
    await userEvent.click(screen.getByRole("checkbox", { name: /^60 waiting/ }));
    await userEvent.click(toolbar().getByRole("button", { name: /^Send 60/ }));
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Send 60" }));

    await screen.findByText("60 of 60 done, 57 sent.");
    expect(screen.getAllByText(/^Skipped Held \d+: A send of this title is still running\.$/)).toHaveLength(3);
  });

  it("names the title the server skipped on a single send, and says nothing when none were skipped", async () => {
    listRequests.mockResolvedValue([candidate({ id: 1, tmdb_id: 1, title: "Title 1" })]);
    sendRequests.mockResolvedValueOnce({
      sent: 0,
      dry_run: false,
      outcomes: [{ id: 1, title: "Title 1", status: "skipped_claimed", detail: "This title was already sent." }],
    });
    renderPage();
    await screen.findByText("Title 1");
    expect(screen.queryByText(/^Skipped /)).toBeNull();
    await userEvent.click(screen.getByRole("checkbox", { name: /^1 waiting/ }));
    await userEvent.click(toolbar().getByRole("button", { name: /^Send/ }));

    expect(await screen.findByText("Skipped Title 1: This title was already sent.")).toBeTruthy();
  });

  it("keeps the skipped note of a send still running when the owner changes the list", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 1, title: "Title 1" }),
      candidate({ id: 2, tmdb_id: 2, title: "Title 2" }),
    ]);
    let finish: (value: Awaited<ReturnType<typeof sendRequests>>) => void = () => {};
    sendRequests.mockImplementationOnce(() => new Promise((resolve) => (finish = resolve)));
    renderPage();
    await screen.findByText("Title 1");
    await userEvent.click(screen.getByRole("checkbox", { name: /^2 waiting/ }));
    await userEvent.click(toolbar().getByRole("button", { name: /^Send/ }));

    await userEvent.selectOptions(screen.getByLabelText("Sort"), "Top rated");
    finish({
      sent: 0,
      dry_run: false,
      outcomes: [{ id: 1, title: "Title 1", status: "skipped_claimed", detail: "This title was already sent." }],
    });

    expect(await screen.findByText("Skipped Title 1: This title was already sent.")).toBeTruthy();
  });

  it("drops the skipped note when the owner next acts or changes the tab", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 1, title: "Title 1" }),
      candidate({ id: 2, tmdb_id: 2, title: "Title 2" }),
    ]);
    sendRequests
      .mockResolvedValueOnce({
        sent: 0,
        dry_run: false,
        outcomes: [{ id: 1, title: "Title 1", status: "skipped_claimed", detail: "This title was already sent." }],
      })
      .mockResolvedValueOnce({
        sent: 0,
        dry_run: false,
        outcomes: [{ id: 2, title: "Title 2", status: "skipped_claimed", detail: "This title was already sent." }],
      });
    renderPage();
    await screen.findByText("Title 1");
    await userEvent.click(screen.getByRole("checkbox", { name: /^2 waiting/ }));
    await userEvent.click(toolbar().getByRole("button", { name: /^Send 2/ }));
    expect(await screen.findByText("Skipped Title 1: This title was already sent.")).toBeTruthy();

    await userEvent.click(screen.getByRole("checkbox", { name: /^2 waiting/ }));
    await userEvent.click(toolbar().getByRole("button", { name: /^Send 2/ }));

    expect(await screen.findByText("Skipped Title 2: This title was already sent.")).toBeTruthy();
    expect(screen.queryByText("Skipped Title 1: This title was already sent.")).toBeNull();

    await userEvent.click(screen.getByRole("tab", { name: /^Sent/ }));
    await userEvent.click(screen.getByRole("tab", { name: /^Waiting/ }));
    expect(screen.queryByText(/^Skipped /)).toBeNull();
  });

  it("says the next batch failed and the rest are still waiting", async () => {
    listRequests.mockResolvedValue(
      Array.from({ length: 60 }, (_, i) => candidate({ id: i + 1, tmdb_id: i + 1, title: `Title ${i + 1}` })),
    );
    sendRequests
      .mockImplementationOnce((ids: number[]) => Promise.resolve({ sent: ids.length, dry_run: false, outcomes: [] }))
      .mockImplementationOnce(() => Promise.reject(new Error("offline")));
    renderPage();
    await screen.findByText("Title 1");
    await userEvent.click(screen.getByRole("checkbox", { name: /^60 waiting/ }));
    await userEvent.click(toolbar().getByRole("button", { name: /^Send 60/ }));
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Send 60" }));

    expect(
      await screen.findByText("25 of 60 done. The next batch failed. The rest are still on the list, so you can send them from there."),
    ).toBeTruthy();
  });

  it("sends 25 or fewer straight away, without asking", async () => {
    listRequests.mockResolvedValue(
      Array.from({ length: 25 }, (_, i) => candidate({ id: i + 1, tmdb_id: i + 1, title: `Title ${i + 1}` })),
    );
    renderPage();
    await screen.findByText("Title 1");
    await userEvent.click(screen.getByRole("checkbox", { name: /^25 waiting/ }));

    await userEvent.click(toolbar().getByRole("button", { name: /^Send 25/ }));

    await waitFor(() => expect(sendRequests).toHaveBeenCalledTimes(1));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(sendRequests.mock.calls[0]?.[0]).toHaveLength(25);
  });

  it("clears every sent title the filters match, not only the page on screen", async () => {
    listRequests.mockResolvedValue(
      Array.from({ length: 130 }, (_, i) =>
        candidate({ id: i + 1, tmdb_id: i + 1, title: `Sent ${i + 1}`, status: "sent" }),
      ),
    );
    renderPage("/requests?tab=sent");
    await screen.findByText("1 to 100 of 130");

    await userEvent.click(screen.getByRole("button", { name: /^Clear all \(130\)/ }));

    await waitFor(() => expect(clearRequests).toHaveBeenCalled());
    expect(clearRequests.mock.calls.flatMap(([ids]) => ids)).toHaveLength(130);
  });

  it("takes several people at once, showing anything any of them wanted", async () => {
    listRequests.mockResolvedValue([
      candidate({
        id: 1,
        tmdb_id: 100,
        title: "Sarah Pick",
        wanters: ["Sarah"],
      }),
      candidate({ id: 2, tmdb_id: 200, title: "Mike Pick", wanters: ["Mike"] }),
      candidate({ id: 3, tmdb_id: 300, title: "Ann Pick", wanters: ["Ann"] }),
    ]);
    renderPage();
    await screen.findByText("Sarah Pick");
    await pickPerson("Sarah");
    await pickPerson("Mike");
    // Union, not intersection — two people picked means "either of them", or the list would empty.
    expect(screen.getByText("Sarah Pick")).toBeTruthy();
    expect(screen.getByText("Mike Pick")).toBeTruthy();
    expect(screen.queryByText("Ann Pick")).toBeNull();
    // Un-ticking the last name goes back to everyone, rather than showing nothing.
    await pickPerson("Sarah");
    await pickPerson("Mike");
    expect(screen.getByText("Ann Pick")).toBeTruthy();
  });

  it("marks the picked names as pressed and clears them with 'Clear filters'", async () => {
    listRequests.mockResolvedValue([
      candidate({
        id: 1,
        tmdb_id: 100,
        title: "Sarah Pick",
        wanters: ["Sarah"],
      }),
      candidate({ id: 2, tmdb_id: 200, title: "Mike Pick", wanters: ["Mike"] }),
    ]);
    renderPage();
    await screen.findByText("Sarah Pick");
    // Nobody picked yet, so there is no chip and everything is on screen.
    expect(screen.queryByText("Sarah (1)")).toBeNull();

    await pickPerson("Sarah");
    expect(screen.getByText("Sarah (1)")).toBeTruthy(); // she is now a chip
    expect(screen.queryByText("Mike Pick")).toBeNull();

    // The same "Clear filters" control that resets the rating/vote floors also drops the names.
    await userEvent.click(
      screen.getByRole("button", { name: "Clear filters" }),
    );
    expect(screen.getByText("Mike Pick")).toBeTruthy();
    expect(screen.queryByText("Sarah (1)")).toBeNull();
  });

  it("takes a person back off with the x on their chip", async () => {
    listRequests.mockResolvedValue([
      candidate({
        id: 1,
        tmdb_id: 100,
        title: "Sarah Pick",
        wanters: ["Sarah"],
      }),
      candidate({ id: 2, tmdb_id: 200, title: "Mike Pick", wanters: ["Mike"] }),
    ]);
    renderPage();
    await screen.findByText("Sarah Pick");
    await pickPerson("Sarah");
    expect(screen.queryByText("Mike Pick")).toBeNull();

    await userEvent.click(
      screen.getByRole("button", { name: "Stop filtering by Sarah" }),
    );

    expect(await screen.findByText("Mike Pick")).toBeTruthy();
  });

  it("says the people filter emptied the tab rather than showing a blank list", async () => {
    // Sarah has nothing waiting, only something sent — picking her on the Sent tab and switching
    // is impossible (tab changes reset the filter), so drive it from a rating floor instead: the
    // point is that an emptied list explains itself for every tab, not just Waiting.
    listRequests.mockResolvedValue([
      candidate({
        id: 1,
        tmdb_id: 100,
        title: "Sent Low",
        status: "sent",
        rating: 5.2,
      }),
      candidate({
        id: 2,
        tmdb_id: 200,
        title: "Sent Lower",
        status: "sent",
        rating: 5.0,
      }),
    ]);
    renderPage("/requests?tab=sent");
    await screen.findByText("Sent Low");
    await openFilters();
    await userEvent.selectOptions(screen.getByLabelText("Rating"), "9+");
    // NOT "Nothing sent yet" — two titles are on file and one control brings them back.
    expect(screen.queryByText(/Nothing sent yet/i)).toBeNull();
    expect(
      screen.getByText(/No sent title clears these filters/i),
    ).toBeTruthy();
  });

  it("offers no 'Wanted by' filter when a single person wanted everything", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 100, title: "One", wanters: ["Sarah"] }),
      candidate({ id: 2, tmdb_id: 200, title: "Two", wanters: ["Sarah"] }),
    ]);
    renderPage();
    await screen.findByText("One");
    // Filtering to the only person there is would hide nothing, so no list of names is offered — the
    // search box still finds titles.
    await userEvent.click(screen.getByRole("combobox", { name: /who wanted them/i }));
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(screen.queryByRole("option", { name: /^Sarah/ })).toBeNull();
  });

  it("does not pick a person with Enter when no list of names is offered", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 100, title: "One", wanters: ["Sarah"] }),
      candidate({ id: 2, tmdb_id: 200, title: "Two", wanters: ["Sarah"] }),
    ]);
    renderPage();
    await screen.findByText("One");

    const box = screen.getByRole("combobox", { name: /who wanted them/i });
    // "sa" matches Sarah, so without the guard Enter would pick her and clear the box.
    await userEvent.type(box, "sa{Enter}");

    expect(screen.queryByRole("button", { name: "Stop filtering by Sarah" })).toBeNull();
    expect(box).toHaveValue("sa");
    expect(box).toHaveAttribute("aria-expanded", "false");
  });

  it("drops a name from the filter once nothing on the tab carries it", async () => {
    // Sarah's only title is sent while her name is ticked. Her chip goes with it, so filtering on
    // her would empty the queue with no visible control to undo — the list falls back to everyone.
    listRequests.mockResolvedValue([
      candidate({
        id: 1,
        tmdb_id: 100,
        title: "Sarah Pick",
        wanters: ["Sarah"],
      }),
      candidate({ id: 2, tmdb_id: 200, title: "Mike Pick", wanters: ["Mike"] }),
    ]);
    renderPage();
    await screen.findByText("Sarah Pick");
    await pickPerson("Sarah");
    expect(screen.queryByText("Mike Pick")).toBeNull();

    listRequests.mockResolvedValue([
      candidate({
        id: 1,
        tmdb_id: 100,
        title: "Sarah Pick",
        status: "sent",
        wanters: ["Sarah"],
      }),
      candidate({ id: 2, tmdb_id: 200, title: "Mike Pick", wanters: ["Mike"] }),
    ]);
    await userEvent.click(
      screen.getByRole("checkbox", { name: /Sarah Pick/i }),
    );
    await userEvent.click(toolbar().getByRole("button", { name: /^Dismiss/i }));
    await waitFor(() => expect(screen.getByText("Mike Pick")).toBeTruthy());
    expect(screen.queryByRole("button", { name: "Stop filtering by Sarah" })).toBeNull();
  });

  it("offers no library split when the queue is a single media type", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Dune", media_type: "movie" }),
      candidate({ id: 2, tmdb_id: 200, title: "Fallout", media_type: "movie" }),
    ]);
    renderPage();
    await screen.findByText("Dune");
    // All movies — a Movies/Shows split would be noise, so it isn't rendered.
    expect(screen.queryByRole("combobox", { name: "Filter by type" })).toBeNull();
  });

  it("keeps rejected titles on their own tab, offered only once something is rejected", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Dune: Part Two", status: "pending" }),
      candidate({
        id: 2,
        tmdb_id: 200,
        title: "Old Reject",
        status: "rejected",
      }),
    ]);
    renderPage();
    await screen.findByText("Dune: Part Two");
    expect(screen.queryByText("Old Reject")).toBeNull();
    await userEvent.click(screen.getByRole("tab", { name: "Rejected (1)" }));
    expect(screen.getByText("Old Reject")).toBeTruthy();
  });

  it("explains where a request came from: which person, which row, and why", async () => {
    listRequests.mockResolvedValue([
      candidate({
        id: 1,
        title: "El Chavo del Ocho",
        wanters: ["Sarah", "Mike"],
        why: [
          {
            user: "Sarah",
            row: "Comedy Classics",
            seed: "Fawlty Towers",
            source: "tmdb_similar",
          },
          {
            user: "Mike",
            row: "Sci-Fi Night",
            seed: "Futurama",
            source: "trakt",
          },
        ],
      }),
    ]);
    renderPage();
    await screen.findByText("El Chavo del Ocho");
    await openDetails("El Chavo del Ocho");
    // Each (person, row) is spelled out with the reason, not just a bare "wanted by 2 people".
    expect(screen.getByText("Comedy Classics")).toBeTruthy();
    expect(
      screen.getByText(/because they watched Fawlty Towers/i),
    ).toBeTruthy();
    expect(screen.getByText("Sci-Fi Night")).toBeTruthy();
    expect(screen.getByText(/because they watched Futurama/i)).toBeTruthy();
  });

  it("names a templated row without showing its placeholders", async () => {
    listRequests.mockResolvedValue([
      candidate({
        why: [{ user: "Sarah", row: "✨ {library_name} Picked for {user}", seed: "", source: "trakt" }],
      }),
    ]);
    renderPage();

    await screen.findByRole("checkbox", { name: /^Select / });
    await userEvent.click(screen.getByRole("button", { name: /^Details for / }));
    expect(screen.getByText("✨ Picked for Sarah")).toBeTruthy();
  });

  it("collapses a long why-list to a few reasons with an expander", async () => {
    const why = Array.from({ length: 6 }, (_, i) => ({
      user: `person${i}`,
      row: "Comedy Classics",
      seed: "Fawlty Towers",
      source: "tmdb_similar",
    }));
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Popular Pick", why }),
    ]);
    renderPage();
    await screen.findByText("Popular Pick");
    await openDetails("Popular Pick");
    // Only the first 3 reasons render; the rest are behind a "+3 more" toggle.
    expect(screen.getByText("person0")).toBeTruthy();
    expect(screen.queryByText("person5")).toBeNull();
    await userEvent.click(
      screen.getByRole("button", { name: /\+3 more reasons/ }),
    );
    expect(screen.getByText("person5")).toBeTruthy();
  });

  it("shows how a seedless pick was suggested when there is no seed", async () => {
    listRequests.mockResolvedValue([
      candidate({
        id: 1,
        title: "Trending Thing",
        why: [
          {
            user: "Sarah",
            row: "Fresh Picks",
            seed: "",
            source: "tmdb_discover",
          },
        ],
      }),
    ]);
    renderPage();
    await screen.findByText("Trending Thing");
    await openDetails("Trending Thing");
    // With no seed there is no "because they watched"; the row still explains how it was suggested.
    expect(screen.getByText("Fresh Picks")).toBeTruthy();
    expect(screen.getByText(/via /i)).toBeTruthy();
    expect(screen.queryByText(/because they watched/i)).toBeNull();
  });

  it("says when only the AI found a title", async () => {
    const found = { user: "Sarah", row: "Get More", source: "ai" };
    listRequests.mockResolvedValue([
      candidate({
        id: 1,
        title: "Heat",
        why: [{ ...found, seed: "Ronin" }, { ...found, user: "Tom", seed: "" }],
      }),
    ]);
    renderPage();
    await screen.findByText("Heat");
    await openDetails("Heat");
    const reasons = screen.getAllByText(/found by AI/).map((line) => line.textContent);
    expect(reasons).toEqual([
      "Sarah in Get More, because they watched Ronin, found by AI",
      "Tom in Get More, found by AI",
    ]);
  });

  it("links each request out to TMDB, IMDb, and Trakt by the right media type", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Dune", tmdb_id: 438631, media_type: "movie" }),
      candidate({
        id: 2,
        title: "Shogun",
        tmdb_id: 202484,
        media_type: "show",
      }),
    ]);
    renderPage();
    await screen.findByText("Dune");
    await openDetails("Dune");
    await openDetails("Shogun");

    const links = screen.getAllByRole("link");
    const href = (name: RegExp, path: string) =>
      links.find(
        (l) =>
          name.test(l.textContent ?? "") &&
          (l as HTMLAnchorElement).href.includes(path),
      );
    // A movie links to /movie/ on TMDB and id_type=movie on Trakt; a show to /tv/ and id_type=show.
    expect(href(/TMDB/, "themoviedb.org/movie/438631")).toBeTruthy();
    expect(
      href(/Trakt/, "trakt.tv/search/tmdb/438631?id_type=movie"),
    ).toBeTruthy();
    expect(href(/TMDB/, "themoviedb.org/tv/202484")).toBeTruthy();
    expect(
      href(/Trakt/, "trakt.tv/search/tmdb/202484?id_type=show"),
    ).toBeTruthy();
    // IMDb links to the title when its id is known, otherwise searches by name. These have no id.
    expect(href(/IMDb/, "imdb.com/find")).toBeTruthy();
  });

  it("names who wanted a title, and falls back to the count when none were recorded", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "With Names", wanters: ["Sarah", "Mike"] }),
      candidate({
        id: 2,
        tmdb_id: 200,
        title: "No Names",
        demand: 3,
        wanters: [],
      }),
    ]);
    renderPage();
    expect(await screen.findByText(/wanted for Sarah and Mike/)).toBeTruthy();
    expect(screen.getByText(/wanted for 3 people/)).toBeTruthy();
  });

  it("shows the display name for each wanter, and the username itself when nobody matches", async () => {
    // `wanters` stores the bare Plex username; every other page shows `display_name || username`.
    getUsers.mockResolvedValue([person("sarah_p89", "Sarah")]);
    listRequests.mockResolvedValue([
      candidate({
        id: 1,
        title: "Poor Things",
        wanters: ["sarah_p89", "ghost_account"],
        why: [
          {
            user: "sarah_p89",
            row: "Comedy Classics",
            seed: "Fawlty Towers",
            source: "tmdb_similar",
          },
        ],
      }),
    ]);
    renderPage();
    await screen.findByText("Poor Things");
    await openDetails("Poor Things");
    // Known username -> the friendly name; unknown one -> itself, never a blank.
    expect(
      await screen.findByText(/wanted for Sarah and ghost_account/),
    ).toBeTruthy();
    // The why-line carries the same usernames, so it resolves them the same way.
    expect(screen.getByText("Sarah")).toBeTruthy();
    expect(screen.queryByText(/sarah_p89/)).toBeNull();
  });

  it("labels the 'Wanted by' chips with display names but still filters on the username", async () => {
    getUsers.mockResolvedValue([
      person("sarah_p89", "Sarah"),
      person("m_jones", "Mike"),
    ]);
    listRequests.mockResolvedValue([
      candidate({
        id: 1,
        tmdb_id: 100,
        title: "Sarah Pick",
        wanters: ["sarah_p89"],
      }),
      candidate({
        id: 2,
        tmdb_id: 200,
        title: "Mike Pick",
        wanters: ["m_jones"],
      }),
    ]);
    renderPage();
    await screen.findByText("Sarah Pick");
    // The chip reads as the person, not as their login...
    // The option reads as the person, not as their login...
    await userEvent.click(screen.getByRole("combobox", { name: /who wanted them/i }));
    expect(await screen.findByRole("option", { name: /^Sarah,/ })).toBeTruthy();
    expect(screen.queryByRole("option", { name: /sarah_p89/ })).toBeNull();

    // ...and picking it still narrows the list, because the filter is keyed on the username.
    await userEvent.click(screen.getByRole("option", { name: /^Sarah,/ }));
    expect(screen.getByText("Sarah Pick")).toBeTruthy();
    expect(screen.queryByText("Mike Pick")).toBeNull();
  });

  it("offers people who have nothing on the page at all", async () => {
    // The names used to be inferred from the titles on screen, and the page loads at most 500. So
    // anyone whose requests were all older than that was missing from the picker — and the filter
    // itself would have found them perfectly well, if only they could be picked. The list of people
    // must not be limited by the page you happen to be looking at.
    getUsers.mockResolvedValue([
      person("sarah_p89", "Sarah"),
      person("quiet_one", "Quiet Pete"),
    ]);
    listRequests.mockResolvedValue([
      candidate({
        id: 1,
        tmdb_id: 100,
        title: "Sarah Pick",
        wanters: ["sarah_p89"],
      }),
      candidate({
        id: 2,
        tmdb_id: 200,
        title: "Sarah Pick Two",
        wanters: ["sarah_p89"],
      }),
    ]);
    renderPage();
    await screen.findByText("Sarah Pick");

    await userEvent.click(screen.getByRole("combobox", { name: /who wanted them/i }));
    const list = await screen.findByRole("listbox");

    // Pete wanted none of the loaded titles, but he is still there to pick...
    expect(
      within(list).getByRole("option", { name: "Quiet Pete" }),
    ).toBeTruthy();
    // ...and carries NO count, because "0" would read as "has never asked for anything" when it
    // only means "nothing of theirs is on this tab".
    expect(
      within(list).queryByRole("option", { name: /Quiet Pete, 0/ }),
    ).toBeNull();
    expect(
      within(list).getByRole("option", { name: /^Sarah, 2 titles/ }),
    ).toBeTruthy();
  });

  it("finds someone by their Plex login as well as their display name", async () => {
    // Whoever invited these people knows them by the login they typed into Plex, so searching for
    // it has to work even though the list shows the friendlier name.
    getUsers.mockResolvedValue([
      person("sarah_p89", "Sarah"),
      person("m_jones", "Mike"),
    ]);
    listRequests.mockResolvedValue([
      candidate({
        id: 1,
        tmdb_id: 100,
        title: "Sarah Pick",
        wanters: ["sarah_p89"],
      }),
      candidate({
        id: 2,
        tmdb_id: 200,
        title: "Mike Pick",
        wanters: ["m_jones"],
      }),
    ]);
    renderPage();
    await screen.findByText("Sarah Pick");

    await userEvent.click(screen.getByRole("combobox", { name: /who wanted them/i }));
    await userEvent.type(
      screen.getByRole("combobox", { name: /who wanted them/i }),
      "p89",
    );

    const list = await screen.findByRole("listbox");
    const options = within(list).getAllByRole("option");
    expect(options).toHaveLength(1);
    expect(options[0]).toHaveAccessibleName(/^Sarah,/);
  });

  it("truncates a long wanters list to two names and a count of the rest", async () => {
    listRequests.mockResolvedValue([
      candidate({
        id: 1,
        title: "Popular",
        wanters: ["Sarah", "Mike", "Ann", "Jo", "Lee"],
      }),
    ]);
    renderPage();
    expect(
      await screen.findByText(/wanted for Sarah, Mike and 3 more/),
    ).toBeTruthy();
  });

  it("sends the selected title by its id", async () => {
    listRequests.mockResolvedValue([candidate({ id: 7, title: "Fallout" })]);
    renderPage();
    await screen.findByText("Fallout");
    await userEvent.click(screen.getByRole("checkbox", { name: /Fallout/i }));
    await userEvent.click(toolbar().getByRole("button", { name: /Send/i }));
    await waitFor(() => expect(sendRequests).toHaveBeenCalledWith([7], false));
  });

  it("rejects the selected title by its id", async () => {
    listRequests.mockResolvedValue([candidate({ id: 9, title: "Ripley" })]);
    renderPage();
    await screen.findByText("Ripley");
    await userEvent.click(screen.getByRole("checkbox", { name: /Ripley/i }));
    await userEvent.click(toolbar().getByRole("button", { name: /Reject/i }));
    await waitFor(() => expect(rejectRequests).toHaveBeenCalledWith([9]));
    // Delete is the other, non-permanent action — reject must not also hard-delete.
    expect(deleteRequests).not.toHaveBeenCalled();
  });

  it("deletes the selected title by its id (the can-come-back action)", async () => {
    listRequests.mockResolvedValue([candidate({ id: 11, title: "Andor" })]);
    renderPage();
    await screen.findByText("Andor");
    await userEvent.click(screen.getByRole("checkbox", { name: /Andor/i }));
    await userEvent.click(toolbar().getByRole("button", { name: /^Dismiss/i }));
    await waitFor(() => expect(deleteRequests).toHaveBeenCalledWith([11]));
    // Delete is not a rejection — it leaves no tombstone.
    expect(rejectRequests).not.toHaveBeenCalled();
  });

  it("lets a rejected title come straight back to Waiting via 'Allow again' (restores, not deletes)", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 21, title: "Blocked Show", status: "rejected" }),
    ]);
    renderPage();
    // No pending title to findByText, so wait on the tab itself before interacting.
    await userEvent.click(
      await screen.findByRole("tab", { name: "Rejected (1)" }),
    );
    await userEvent.click(screen.getByRole("button", { name: /Allow again/i }));
    // Restore (back to pending) — NOT delete: the item must reappear in Waiting, not vanish.
    await waitFor(() => expect(restoreRequests).toHaveBeenCalledWith([21]));
    expect(deleteRequests).not.toHaveBeenCalled();
  });

  it("restores every rejected title at once with 'Allow all again'", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 21, title: "Blocked One", status: "rejected" }),
      candidate({
        id: 22,
        tmdb_id: 222,
        title: "Blocked Two",
        status: "rejected",
      }),
    ]);
    renderPage();
    await userEvent.click(
      await screen.findByRole("tab", { name: "Rejected (2)" }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: /Allow all again/i }),
    );
    // Bulk restore is a set operation — assert both ids reached it, order-independent (the list is
    // sorted for display, so the mutate order follows the sort, not insertion order).
    await waitFor(() => expect(restoreRequests).toHaveBeenCalled());
    expect(
      [...(restoreRequests.mock.calls.at(-1)?.[0] ?? [])].sort((a, b) => a - b),
    ).toEqual([21, 22]);
  });

  it("reads as off — and cannot send — when requests are disabled but candidates are on file", async () => {
    // The "off" state used to depend on the inbox being EMPTY, so stale candidates rendered the
    // full inbox with a live Send button on a feature the owner had turned off.
    getSettings.mockResolvedValue({ "requests.enabled": false });
    listRequests.mockResolvedValue([candidate({ id: 3, title: "Fallout" })]);
    renderPage();

    expect(await screen.findByText(/Requests are off/i)).toBeTruthy();
    expect(screen.getByText("Fallout")).toBeTruthy();
    expect(toolbar().getByRole("button", { name: /^Send/ })).toBeDisabled();
    expect(toolbar().getByRole("button", { name: /Reject/i })).toBeDisabled();
    expect(screen.getByRole("checkbox", { name: /Fallout/i })).toBeDisabled();
  });

  it("keeps the inbox actionable while requests are on", async () => {
    listRequests.mockResolvedValue([candidate({ id: 3, title: "Fallout" })]);
    renderPage();

    expect(await screen.findByText("Fallout")).toBeTruthy();
    expect(screen.queryByText(/Requests are off/i)).toBeNull();
    expect(
      screen.getByRole("checkbox", { name: /Fallout/i }),
    ).not.toBeDisabled();
  });

  /**
   * Discussion #87: judging a pile of unfamiliar titles meant opening a tab per row and then coming
   * back to the bulk toolbar. The synopsis and the per-row buttons are the two halves of that.
   */
  describe("deciding one title at a time", () => {
    it("expands request details without selecting the title", async () => {
      listRequests.mockResolvedValue([candidate({ id: 1, title: "Sinners", overview: "A synopsis to review." })]);
      renderPage();
      await screen.findByText("Sinners");
      const toggle = screen.getByRole("button", { name: "Details for Sinners" });
      expect(toggle).toHaveAttribute("aria-expanded", "false");
      await openDetails("Sinners");
      expect(toggle).toHaveAttribute("aria-expanded", "true");
      // Reading the story must not tick the title for the next bulk action.
      await userEvent.click(screen.getByText("A synopsis to review."));
      expect(screen.getByRole("checkbox", { name: "Select Sinners" })).not.toBeChecked();
      expect(screen.getByRole("link", { name: /Trakt/ })).toHaveAttribute("href", expect.stringContaining("trakt.tv/search/tmdb/"));
    });

    it("gives each title one visible action, with Reject and Dismiss explained in a menu", async () => {
      listRequests.mockResolvedValue([candidate({ id: 1, title: "Sinners" })]);
      renderPage();
      await screen.findByText("Sinners");
      const group = screen.getByRole("group", { name: "Actions for Sinners" });
      expect(within(group).getByRole("button", { name: /^Send to / })).toBeVisible();
      expect(within(group).getByLabelText("More actions for Sinners")).toBeTruthy();
      expect(within(group).getByRole("button", { name: /^Reject: never suggest it again/ })).toBeTruthy();
      expect(within(group).getByRole("button", { name: /^Dismiss: remove it for now, may come back/ })).toBeTruthy();
      expect(screen.getByRole("checkbox", { name: "Select Sinners" })).not.toBeChecked();
    });

    it("shows TMDB's synopsis on a waiting title", async () => {
      listRequests.mockResolvedValue([
        candidate({
          id: 1,
          title: "Sinners",
          overview: "Twin brothers return home to a waiting evil.",
        }),
      ]);
      renderPage();
      await screen.findByText("Sinners");
      await openDetails("Sinners");
      expect(
        await screen.findByText("Twin brothers return home to a waiting evil."),
      ).toBeTruthy();
    });

    it("draws no synopsis block at all when there is no synopsis", async () => {
      // A pre-0071 row waiting on its next run, or a title TMDB has no text for. An empty paragraph
      // would leave a gap on the card that reads as still-loading.
      listRequests.mockResolvedValue([
        candidate({ id: 1, title: "Sinners", overview: "   " }),
      ]);
      renderPage();
      await screen.findByText("Sinners");
      await openDetails("Sinners");
      // The heading is the only paragraph left in the story column.
      expect(screen.getByText("The story").parentElement!.querySelectorAll("p")).toHaveLength(1);
    });

    it("sends one title from its own row without ticking anything", async () => {
      listRequests.mockResolvedValue([
        candidate({ id: 7, title: "Fallout" }),
        candidate({ id: 8, tmdb_id: 200, title: "Andor" }),
      ]);
      renderPage();
      await screen.findByText("Fallout");
      await userEvent.click(
        rowActions("Fallout").getByRole("button", { name: /Send/i }),
      );
      // Exactly this title — not the whole visible page, which is what a mis-wired row button
      // acting on `selectedPending` (empty) or on `pendingShown` would have done.
      await waitFor(() =>
        expect(sendRequests).toHaveBeenCalledWith([7], false),
      );
    });

    it("rejects and deletes one title from its own row, each on the right id", async () => {
      listRequests.mockResolvedValue([
        candidate({ id: 7, title: "Fallout" }),
        candidate({ id: 8, tmdb_id: 200, title: "Andor" }),
      ]);
      renderPage();
      await screen.findByText("Andor");

      await userEvent.click(
        rowActions("Andor").getByRole("button", { name: /Reject/i }),
      );
      await waitFor(() => expect(rejectRequests).toHaveBeenCalledWith([8]));
      expect(deleteRequests).not.toHaveBeenCalled();

      await userEvent.click(
        rowActions("Fallout").getByRole("button", { name: /^Dismiss/i }),
      );
      await waitFor(() => expect(deleteRequests).toHaveBeenCalledWith([7]));
    });

    it("does not disturb a batch the owner has half-assembled", async () => {
      // The row buttons and the checkboxes are two ways through the same list. Deciding one title
      // must not silently drop the selection someone was building up for the toolbar.
      listRequests.mockResolvedValue([
        candidate({ id: 7, title: "Fallout" }),
        candidate({ id: 8, tmdb_id: 200, title: "Andor" }),
      ]);
      renderPage();
      await screen.findByText("Fallout");
      await userEvent.click(screen.getByRole("checkbox", { name: /Andor/i }));

      await userEvent.click(
        rowActions("Fallout").getByRole("button", { name: /^Dismiss/i }),
      );
      await waitFor(() => expect(deleteRequests).toHaveBeenCalledWith([7]));
      expect(screen.getByRole("checkbox", { name: /Andor/i })).toBeChecked();
    });

    it("does not tick the row it is acting on", async () => {
      listRequests.mockResolvedValue([candidate({ id: 7, title: "Fallout" })]);
      renderPage();
      await screen.findByText("Fallout");
      await userEvent.click(
        rowActions("Fallout").getByRole("button", { name: /Send/i }),
      );
      expect(
        screen.getByRole("checkbox", { name: /Fallout/i }),
      ).not.toBeChecked();
    });

    it("names no person for a title an AI agent row asked for on everyone's behalf", async () => {
      listRequests.mockResolvedValue([
        candidate({ id: 7, title: "Fallout", why: [{ user: "", row: "What’s new", seed: "", source: "" }] }),
      ]);
      renderPage();
      await screen.findByText("Fallout");
      await openDetails("Fallout");

      expect(screen.getByText(/^For everyone, in/)).toHaveTextContent("For everyone, in What’s new");
    });

    it("does not tick the row when the click lands on a look-up link or the why expander", async () => {
      // The card was a <label>, which by spec does nothing for clicks targeted at interactive
      // descendants — so links and the expander never selected the row. Re-creating
      // click-anywhere-to-select on a plain div means re-creating that exclusion by hand, and
      // without it the exact workflow #87 is about (open TMDB to research an unfamiliar title)
      // silently ticks the row, and the next toolbar Reject takes a title nobody chose.
      listRequests.mockResolvedValue([
        candidate({
          id: 7,
          title: "Fallout",
          why: [
            {
              user: "sarah",
              row: "Picked for You",
              seed: "Mad Max",
              source: "tmdb_similar",
            },
            {
              user: "mike",
              row: "Picked for You",
              seed: "The Last of Us",
              source: "tmdb_similar",
            },
            {
              user: "james",
              row: "Sci-Fi",
              seed: "Dune",
              source: "trakt_related",
            },
            // A fourth, because WhyBreakdown only draws the expander past LIMIT = 3.
            {
              user: "kim",
              row: "Sci-Fi",
              seed: "Alien",
              source: "tmdb_similar",
            },
          ],
        }),
      ]);
      renderPage();
      await screen.findByText("Fallout");
      await openDetails("Fallout");
      const box = screen.getByRole("checkbox", { name: /Fallout/i });

      await userEvent.click(screen.getByRole("link", { name: /TMDB/i }));
      expect(box).not.toBeChecked();

      await userEvent.click(
        screen.getByRole("button", { name: /more reason/i }),
      );
      expect(box).not.toBeChecked();

      // ...and the plain card surface still selects, which is the whole point of the handler.
      await userEvent.click(screen.getByText("Fallout"));
      expect(box).toBeChecked();
    });

    it("drops the decided title from a batch without clearing the rest", async () => {
      // `busy` goes false when the POST resolves, before the refetched list lands. Leaving the
      // decided id in the selection lets the toolbar act on it inside that window.
      listRequests.mockResolvedValue([
        candidate({ id: 7, title: "Fallout" }),
        candidate({ id: 8, tmdb_id: 200, title: "Andor" }),
      ]);
      renderPage();
      await screen.findByText("Fallout");
      await userEvent.click(screen.getByRole("checkbox", { name: /Fallout/i }));
      await userEvent.click(screen.getByRole("checkbox", { name: /Andor/i }));

      await userEvent.click(
        rowActions("Fallout").getByRole("button", { name: /Send/i }),
      );
      await waitFor(() =>
        expect(sendRequests).toHaveBeenCalledWith([7], false),
      );
      expect(
        screen.getByRole("checkbox", { name: /Fallout/i }),
      ).not.toBeChecked();
      expect(screen.getByRole("checkbox", { name: /Andor/i })).toBeChecked();
    });

    it("cannot act on a row while requests are off", async () => {
      getSettings.mockResolvedValue({ "requests.enabled": false });
      listRequests.mockResolvedValue([candidate({ id: 7, title: "Fallout" })]);
      renderPage();
      await screen.findByText("Fallout");
      const row = rowActions("Fallout");
      expect(row.getByRole("button", { name: /Send/i })).toBeDisabled();
      expect(row.getByRole("button", { name: /^Dismiss/i })).toBeDisabled();
      expect(row.getByRole("button", { name: /Reject/i })).toBeDisabled();
    });
  });
  /** An answer the test holds back, so the page is seen while the next list is still loading. */
  function holdNextList() {
    let release!: () => void;
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    const rows = listRequests();
    listRequests.mockImplementationOnce(async () => {
      await held;
      return rows;
    });
    return release;
  }

  it("locks the old rows while the next list loads, so nothing is ticked or sent from them", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Harbour Lights" }),
      candidate({ id: 2, tmdb_id: 2, title: "Night Ferry" }),
    ]);
    renderPage();
    await screen.findByText("Harbour Lights");
    const release = holdNextList();

    await userEvent.selectOptions(screen.getByLabelText("Sort"), "rating");

    const row = screen.getByRole("checkbox", { name: "Select Harbour Lights" });
    expect(row).toBeDisabled();
    expect(screen.getByRole("checkbox", { name: /waiting$/ })).toBeDisabled();
    expect(rowActions("Harbour Lights").getByRole("button", { name: "Send to Radarr" })).toBeDisabled();
    await userEvent.click(screen.getByText("Harbour Lights"));
    expect(row).not.toBeChecked();

    release();
    await waitFor(() => expect(screen.getByRole("checkbox", { name: "Select Harbour Lights" })).toBeEnabled());
    expect(screen.getByRole("checkbox", { name: "Select Harbour Lights" })).not.toBeChecked();
  });

  it("shows no rows from the other tab while the new tab loads", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Harbour Lights" }),
      candidate({ id: 2, tmdb_id: 2, title: "Night Ferry", status: "sent" }),
    ]);
    renderPage();
    await screen.findByText("Harbour Lights");
    const release = holdNextList();

    await userEvent.click(screen.getByRole("tab", { name: /^Sent/ }));

    expect(screen.queryByText("Harbour Lights")).toBeNull();
    expect(screen.queryByRole("button", { name: /^Clear all/ })).toBeNull();
    release();
    expect(await screen.findByText("Night Ferry")).toBeTruthy();
  });

  it("drops the typed search from the very next request when the tab changes", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Harbour Lights" }),
      candidate({ id: 3, tmdb_id: 3, title: "Harbour Town" }),
      candidate({ id: 2, tmdb_id: 2, title: "Night Ferry", status: "sent" }),
    ]);
    renderPage();
    await screen.findByText("Harbour Lights");
    await userEvent.type(screen.getByRole("combobox", { name: /who wanted them/i }), "harbour");
    // The page draws the search chip a moment before it sends the request, so the chip alone is too early.
    await waitFor(() => expect(listRequestsPage).toHaveBeenLastCalledWith(expect.objectContaining({ q: "harbour" })));
    listRequestsPage.mockClear();

    await userEvent.click(screen.getByRole("tab", { name: /^Sent/ }));

    expect(await screen.findByText("Night Ferry")).toBeTruthy();
    expect(listRequestsPage.mock.calls.length).toBeGreaterThan(0);
    expect(listRequestsPage.mock.calls.filter(([params]) => params.q !== undefined)).toEqual([]);
    expect(screen.queryByRole("button", { name: "Clear the search" })).toBeNull();
  });

  const REFUSED = "The server said no to that.";
  const refuse = () => Promise.reject(new ApiError(500, REFUSED));
  const click = async (name: string | RegExp) => userEvent.click(screen.getByRole("button", { name }));

  it.each([
    {
      action: "a single send",
      status: "pending",
      run: async () => {
        sendRequests.mockImplementationOnce(refuse);
        await userEvent.click(rowActions("Harbour Lights").getByRole("button", { name: "Send to Radarr" }));
      },
    },
    {
      action: "Reject",
      status: "pending",
      run: async () => {
        rejectRequests.mockImplementationOnce(refuse);
        await userEvent.click(rowActions("Harbour Lights").getByRole("button", { name: /^Reject:/ }));
      },
    },
    {
      action: "Dismiss",
      status: "pending",
      run: async () => {
        deleteRequests.mockImplementationOnce(refuse);
        await userEvent.click(rowActions("Harbour Lights").getByRole("button", { name: /^Dismiss:/ }));
      },
    },
    {
      action: "Allow again",
      status: "rejected",
      run: async () => {
        restoreRequests.mockImplementationOnce(refuse);
        await click("Allow again");
      },
    },
    {
      action: "Clear",
      status: "sent",
      run: async () => {
        clearRequests.mockImplementationOnce(refuse);
        await click("Clear");
      },
    },
    {
      action: "Request again",
      status: "sent",
      run: async () => {
        requestAgain.mockImplementationOnce(refuse);
        await click("Request again");
        await click("Put it back");
      },
    },
  ])("says why $action failed, and keeps the title listed", async ({ status, run }) => {
    listRequests.mockResolvedValue([candidate({ id: 1, title: "Harbour Lights", status })]);
    renderPage(`/requests?tab=${status === "pending" ? "waiting" : status}`);
    await screen.findByText("Harbour Lights");

    await run();

    expect(await screen.findByRole("alert")).toHaveTextContent(REFUSED);
    expect(screen.getByText("Harbour Lights")).toBeTruthy();
  });

  it("says why a retry could not be allowed", async () => {
    listRequests.mockResolvedValue([]);
    listAcquisitionClaims.mockResolvedValue({
      items: [
        { id: 1, candidate_id: 10, origin: "manual", title: "Unknown send", tmdb_id: 10, media_type: "movie", destination: "Radarr", status: "outcome_unknown", created_at: "2026-10-05T00:00:00+00:00", external_started_at: null, finished_at: null, review_token: "a".repeat(64) },
      ],
      next_offset: null,
    });
    releaseAcquisitionClaim.mockImplementationOnce(refuse);
    renderPage();
    await screen.findByText("Unknown send");

    await click("Allow retry");

    expect(await screen.findByRole("alert")).toHaveTextContent(REFUSED);
  });

  const manyTitles = (status: RequestCandidate["status"], count = 130) =>
    Array.from({ length: count }, (_, i) => candidate({ id: i + 1, tmdb_id: i + 1, title: `Title ${i + 1}`, status }));

  it.each([
    { action: "Select all", status: "pending", press: /^Select all 130 titles/ },
    { action: "Clear all", status: "sent", press: /^Clear all \(130\)/ },
    { action: "Allow all again", status: "rejected", press: /^Allow all again \(130\)/ },
  ])("says why $action could not list every title", async ({ status, press }) => {
    listRequests.mockResolvedValue(manyTitles(status));
    renderPage(`/requests?tab=${status === "pending" ? "waiting" : status}`);
    await screen.findByText("Title 130");
    if (status === "pending") await userEvent.click(screen.getByRole("checkbox", { name: /^130 waiting/ }));
    listRequestIds.mockImplementationOnce(() => {
      throw new ApiError(500, REFUSED);
    });

    await click(press);

    expect(await screen.findByRole("alert")).toHaveTextContent(REFUSED);
    expect(clearRequests).not.toHaveBeenCalled();
    expect(restoreRequests).not.toHaveBeenCalled();
  });

  it("says why the list could not load, and loads it on Try again", async () => {
    listRequests.mockResolvedValue([candidate({ id: 1, title: "Harbour Lights" })]);
    listRequests.mockImplementationOnce(refuse);
    renderPage();
    expect(await screen.findByText(REFUSED)).toBeTruthy();

    await click("Try again");

    expect(await screen.findByText("Harbour Lights")).toBeTruthy();
  });

  it("moves back a page when an action empties the last one", async () => {
    listRequests.mockResolvedValue(manyTitles("pending", 101));
    renderPage();
    await screen.findByText("Title 101");
    await click("Next");
    await screen.findByText("Title 1");
    listRequests.mockResolvedValue(manyTitles("pending", 101).slice(1));

    await userEvent.click(rowActions("Title 1").getByRole("button", { name: /^Dismiss:/ }));

    expect(await screen.findByText("Title 101")).toBeTruthy();
    expect(screen.queryByText("Title 1")).toBeNull();
  });

  it("goes back to All types once the picked type has nothing left", async () => {
    const movie = candidate({ id: 1, title: "Harbour Lights" });
    listRequests.mockResolvedValue([movie, candidate({ id: 2, tmdb_id: 2, title: "Night Ferry", media_type: "show" })]);
    renderPage();
    await screen.findByText("Harbour Lights");
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Filter by type" }), "show");
    listRequests.mockResolvedValue([movie]);

    await userEvent.click(rowActions("Night Ferry").getByRole("button", { name: /^Dismiss:/ }));

    expect(await screen.findByText("Harbour Lights")).toBeTruthy();
    expect(screen.queryByRole("combobox", { name: "Filter by type" })).toBeNull();
  });
});

/**
 * The Arr badge. Three of its four states used to render as the same nothing: a lookup still in
 * flight, an app that never answered, and a title genuinely absent from both. The query also
 * fetched ONCE with no polling and nothing ever invalidated it, so two of those three were states
 * you could sit in indefinitely with no way to tell which you were in.
 */
describe("RequestsPage — the header", () => {
  // Six stacked rows sat above the first title: two sets of buttons, three dropdowns, a person search,
  // a paragraph repeating the page subtitle, and a second paragraph explaining Delete and Reject.
  const twoWaitingOneSent = () =>
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 100, title: "Acclaimed", rating: 9.1, wanters: ["sarah"] }),
      candidate({ id: 2, tmdb_id: 200, title: "Middling", rating: 5.2, wanters: ["mike"] }),
      candidate({ id: 3, tmdb_id: 300, title: "Sent One", status: "sent", wanters: ["ann"] }),
    ]);

  it("shows Waiting and Sent as tabs, since they are two lists rather than two filters", async () => {
    twoWaitingOneSent();
    renderPage();

    const tabs = await screen.findByRole("tablist", { name: "Which requests to show" });
    const waiting = within(tabs).getByRole("tab", { name: "Waiting (2)" });
    expect(waiting).toHaveAttribute("aria-selected", "true");
    await userEvent.click(within(tabs).getByRole("tab", { name: "Sent (1)" }));
    expect(within(tabs).getByRole("tab", { name: "Sent (1)" })).toHaveAttribute("aria-selected", "true");
    expect(await screen.findByText("Sent One")).toBeTruthy();
  });

  it("finds a title by typing its name in the search", async () => {
    twoWaitingOneSent();
    renderPage();
    await screen.findByText("Middling");

    await userEvent.type(screen.getByRole("combobox", { name: /who wanted them/i }), "accl");

    // The search goes to the server once typing pauses.
    await waitFor(() => expect(screen.queryByText("Middling")).toBeNull());
    expect(screen.getByText("Acclaimed")).toBeTruthy();
  });

  it("finds titles by who wanted them in the same search", async () => {
    twoWaitingOneSent();
    renderPage();
    await screen.findByText("Middling");

    await userEvent.type(screen.getByRole("combobox", { name: /who wanted them/i }), "mike");

    await waitFor(() => expect(screen.queryByText("Acclaimed")).toBeNull());
    expect(screen.getByText("Middling")).toBeTruthy();
  });

  it("keeps rating and votes behind one Filters button, and shows an active floor as a removable chip", async () => {
    twoWaitingOneSent();
    renderPage();
    await screen.findByText("Middling");
    expect(screen.queryByLabelText("Rating")).toBeNull();

    await openFilters();
    await userEvent.selectOptions(screen.getByLabelText("Rating"), "8+");

    expect(screen.getByRole("button", { name: /^Filters/ })).toHaveTextContent("1");
    expect(screen.queryByText("Middling")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Remove the Rating 8+ filter" }));
    expect(screen.getByText("Middling")).toBeTruthy();
  });

  it("shows the typed search as a chip, so it can be cleared once nothing matches it", async () => {
    // Search "dune", send Dune, and Arrival is the only title left: the text still filters, and the chip
    // is what takes it off.
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 100, title: "Dune" }),
      candidate({ id: 2, tmdb_id: 200, title: "Arrival" }),
    ]);
    renderPage();
    await screen.findByText("Arrival");
    await userEvent.type(screen.getByRole("combobox", { name: /who wanted them/i }), "dune");
    expect(await screen.findByText("“dune”")).toBeTruthy();

    listRequests.mockResolvedValue([candidate({ id: 2, tmdb_id: 200, title: "Arrival" })]);
    await userEvent.click(screen.getByRole("checkbox", { name: "Select Dune" }));
    await userEvent.click(toolbar().getByRole("button", { name: /^Dismiss/i }));

    // Nothing matches "dune" any more, and the chip is still there to take the search off.
    expect(await screen.findByText(/No waiting title clears these filters/i)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Clear the search" }));
    expect(await screen.findByText("Arrival")).toBeTruthy();
  });

  it("moves between tabs with the arrow keys, and labels the panel by its tab", async () => {
    twoWaitingOneSent();
    renderPage();
    const waiting = await screen.findByRole("tab", { name: "Waiting (2)" });
    expect(waiting).toHaveAttribute("tabindex", "0");
    expect(screen.getByRole("tab", { name: "Sent (1)" })).toHaveAttribute("tabindex", "-1");

    waiting.focus();
    await userEvent.keyboard("{ArrowRight}");

    const sentTab = screen.getByRole("tab", { name: "Sent (1)" });
    expect(sentTab).toHaveAttribute("aria-selected", "true");
    expect(sentTab).toHaveFocus();
    expect(screen.getByRole("tabpanel", { name: "Sent (1)" })).toBeTruthy();
  });

  it("does not repeat the page subtitle above the list", async () => {
    twoWaitingOneSent();
    renderPage();
    await screen.findByText("Middling");

    expect(screen.getAllByText("Titles your people want that aren’t in your library.")).toHaveLength(1);
  });

  it("turns the select-all row into an action bar that can clear the selection", async () => {
    twoWaitingOneSent();
    renderPage();
    await screen.findByText("Middling");

    await userEvent.click(screen.getByRole("checkbox", { name: "Select Acclaimed" }));

    expect(screen.getByText("1 selected")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Clear selection" }));
    expect(screen.getByText("2 waiting")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Clear selection" })).toBeNull();
  });
});

describe("RequestsPage — the language filter", () => {
  // The approved design put rating, votes AND language in the one Filters menu; only the first two
  // shipped. A title's `language` is TMDB's original language, "" when none was recorded.
  const mixedLanguages = () =>
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 100, title: "Parasite", language: "ko", rating: 8.5 }),
      candidate({ id: 2, tmdb_id: 200, title: "Amélie", language: "fr", rating: 7.9 }),
      candidate({ id: 3, tmdb_id: 300, title: "Dune", language: "en", rating: 8.3 }),
      candidate({ id: 4, tmdb_id: 400, title: "Legacy Title", language: "", rating: 7.0 }),
      candidate({ id: 5, tmdb_id: 500, title: "Shogun", language: "ja", status: "sent" }),
      candidate({ id: 6, tmdb_id: 600, title: "Oldboy", language: "ko", status: "sent" }),
    ]);

  const pickLanguage = async (name: string) => {
    await openFilters();
    await userEvent.selectOptions(screen.getByLabelText("Language"), name);
  };

  it("offers the languages on this tab by name, with Any first and Unknown last", async () => {
    mixedLanguages();
    renderPage();
    await screen.findByText("Parasite");

    await openFilters();

    const select = screen.getByLabelText("Language");
    // Japanese is only on the Sent tab, so offering it here could only empty the list.
    expect(within(select).getAllByRole("option").map((o) => o.textContent)).toEqual([
      "Any",
      "English",
      "French",
      "Korean",
      "Unknown",
    ]);
    expect(select).toHaveDisplayValue("Any");
  });

  it("shows only titles in the picked language, counted on the Filters button and removable as a chip", async () => {
    mixedLanguages();
    renderPage();
    await screen.findByText("Parasite");

    await pickLanguage("Korean");

    expect(screen.getByText("Parasite")).toBeTruthy();
    expect(screen.queryByText("Amélie")).toBeNull();
    expect(screen.queryByText("Dune")).toBeNull();
    expect(screen.queryByText("Legacy Title")).toBeNull();
    expect(screen.getByRole("button", { name: /^Filters/ })).toHaveTextContent("1");

    await userEvent.selectOptions(screen.getByLabelText("Rating"), "7+");
    expect(screen.getByRole("button", { name: /^Filters/ })).toHaveTextContent("2");

    await userEvent.click(screen.getByRole("button", { name: "Remove the Korean language filter" }));
    expect(screen.getByText("Amélie")).toBeTruthy();
    expect(screen.getByText("Dune")).toBeTruthy();
    expect(screen.getByLabelText("Language")).toHaveDisplayValue("Any");
    expect(screen.getByRole("button", { name: /^Filters/ })).toHaveTextContent("1");
  });

  it("hides a title of unknown language once a language is picked, and finds it under Unknown", async () => {
    // A title with no recorded language cannot be said to be in English, so picking English hides it
    // — and Unknown is offered so that no title on the tab is unreachable through the menu.
    mixedLanguages();
    renderPage();
    await screen.findByText("Parasite");

    await pickLanguage("English");
    expect(screen.getByText("Dune")).toBeTruthy();
    expect(screen.queryByText("Legacy Title")).toBeNull();

    await pickLanguage("Unknown");
    expect(screen.getByText("Legacy Title")).toBeTruthy();
    expect(screen.queryByText("Dune")).toBeNull();
    expect(screen.getByRole("button", { name: "Remove the unknown language filter" })).toBeTruthy();
  });

  it("is dropped by Clear filters and by a tab change, like the rating and vote floors", async () => {
    mixedLanguages();
    renderPage();
    await screen.findByText("Parasite");

    await pickLanguage("Korean");
    await userEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(await screen.findByText("Dune")).toBeTruthy();
    expect(screen.getByLabelText("Language")).toHaveDisplayValue("Any");
    expect(screen.queryByRole("button", { name: "Remove the Korean language filter" })).toBeNull();

    await pickLanguage("Korean");
    // The tab badges follow the filters, so only Oldboy is Korean.
    await userEvent.click(screen.getByRole("tab", { name: "Sent (1)" }));
    // Shogun is Japanese: a Korean filter carried across would hide it.
    expect(await screen.findByText("Shogun")).toBeTruthy();
    expect(screen.getByText("Oldboy")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Remove the Korean language filter" })).toBeNull();
  });

  it("narrows the Sent tab by the languages on that tab", async () => {
    mixedLanguages();
    renderPage("/requests?tab=sent");
    await screen.findByText("Shogun");

    await openFilters();
    expect(
      within(screen.getByLabelText("Language")).getAllByRole("option").map((o) => o.textContent),
    ).toEqual(["Any", "Japanese", "Korean"]);
    await userEvent.selectOptions(screen.getByLabelText("Language"), "Japanese");

    expect(screen.getByText("Shogun")).toBeTruthy();
    expect(screen.queryByText("Oldboy")).toBeNull();
  });

  it("gives no rating for a title nobody has rated", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 100, title: "Parasite", rating: 8.5 }),
      candidate({ id: 2, tmdb_id: 200, title: "Dune", rating: 0 }),
    ]);
    renderPage();
    await screen.findByText("Dune");

    expect(screen.getByText(/^Movie, 8\.5, /)).toBeInTheDocument();
    expect(screen.queryByText(/0\.0/)).not.toBeInTheDocument();
  });

  it("says the filters emptied the list and names the control that brings the titles back", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 100, title: "Parasite", language: "ko", rating: 7.5 }),
      candidate({ id: 2, tmdb_id: 200, title: "Dune", language: "en", rating: 8.5 }),
    ]);
    renderPage();
    await screen.findByText("Parasite");

    // Each leaves a title on its own; together they leave none.
    await pickLanguage("Korean");
    await userEvent.selectOptions(screen.getByLabelText("Rating"), "8+");

    expect(screen.getByText(/No waiting title clears these filters/i)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Remove the Korean language filter" })).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(screen.getByText("Parasite")).toBeTruthy();
    expect(screen.getByText("Dune")).toBeTruthy();
  });

  it("offers no language choice when every title on the tab is in the same language", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 100, title: "Dune", language: "en" }),
      candidate({ id: 2, tmdb_id: 200, title: "Arrival", language: "en" }),
    ]);
    renderPage();
    await screen.findByText("Dune");

    await openFilters();

    // Picking the only language there is would hide nothing.
    expect(screen.getByLabelText("Rating")).toBeTruthy();
    expect(screen.queryByLabelText("Language")).toBeNull();
  });

  it("drops the language once nothing on the tab is in it", async () => {
    // Parasite is the only Korean title waiting. Once it goes, filtering on Korean would empty the
    // queue for a reason the menu no longer offers — the list falls back to every language.
    mixedLanguages();
    renderPage();
    await screen.findByText("Parasite");
    await pickLanguage("Korean");
    expect(screen.queryByText("Dune")).toBeNull();

    listRequests.mockResolvedValue([
      candidate({ id: 2, tmdb_id: 200, title: "Amélie", language: "fr", rating: 7.9 }),
      candidate({ id: 3, tmdb_id: 300, title: "Dune", language: "en", rating: 8.3 }),
      candidate({ id: 4, tmdb_id: 400, title: "Legacy Title", language: "", rating: 7.0 }),
    ]);
    await userEvent.click(screen.getByRole("checkbox", { name: "Select Parasite" }));
    await userEvent.click(toolbar().getByRole("button", { name: /^Dismiss/i }));

    await waitFor(() => expect(screen.getByText("Dune")).toBeTruthy());
    expect(screen.queryByRole("button", { name: "Remove the Korean language filter" })).toBeNull();
    expect(screen.getByLabelText("Language")).toHaveDisplayValue("Any");
  });
});

describe("RequestsPage — what Sonarr/Radarr has", () => {
  it("says nothing about a lookup still in flight, which the owner can do nothing with", async () => {
    listRequests.mockResolvedValue([candidate({ id: 1, title: "Dune" })]);
    getArrStatus.mockReturnValue(new Promise(() => {}));
    renderPage();

    await screen.findByText("Dune");
    expect(screen.queryByText(/Checking/i)).toBeNull();
    expect(screen.queryByText(/Already in/)).toBeNull();
  });

  it("says so when the lookup itself fails, rather than looking as if nothing is there", async () => {
    listRequests.mockResolvedValue([candidate({ id: 1, title: "Dune" })]);
    getArrStatus.mockRejectedValue(new ApiError(500, ""));
    renderPage();

    expect(await screen.findByText(/Couldn’t check what Radarr, Sonarr or Overseerr already have/)).toBeInTheDocument();
  });

  it("puts a send that failed on the title's own line, and leaves a routine reason in the details", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Dune", detail: "TMDB has no TheTVDB id for this show, and Sonarr needs one. Add it in Sonarr yourself" }),
      candidate({ id: 2, tmdb_id: 200, title: "Shogun", detail: "wanted by fewer than 3 people" }),
    ]);
    renderPage();

    expect(await screen.findByText(/Add it in Sonarr yourself/)).toBeInTheDocument();
    expect(screen.queryByText(/fewer than 3 people/i)).toBeNull();
  });

  it("shows what the app reported once the lookup lands", async () => {
    listRequests.mockResolvedValue([candidate({ id: 1, title: "Dune" })]);
    getArrStatus.mockResolvedValue({
      statuses: { "1": "downloaded" },
      radarr: "ok",
      sonarr: "off", overseerr: "off",
    });
    renderPage();

    expect(await screen.findByText("Downloaded")).toBeInTheDocument();
    expect(screen.queryByText(/Checking/i)).toBeNull();
  });

  it("names an app it couldn't reach instead of drawing nothing", async () => {
    // The bug: a failed lookup is swallowed server-side so one app being down can't blank the
    // other, which left an unreachable Radarr looking exactly like "Radarr tracks none of these".
    listRequests.mockResolvedValue([candidate({ id: 1, title: "Dune" })]);
    getArrStatus.mockResolvedValue({
      statuses: {},
      radarr: "unreachable",
      sonarr: "ok", overseerr: "off",
    });
    renderPage();

    expect(await screen.findByText(/Can.t reach Radarr/i)).toBeInTheDocument();
  });

  it("blames only the app that is down, per title", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Dune", media_type: "movie" }),
      candidate({
        id: 2,
        tmdb_id: 200,
        title: "Shogun",
        media_type: "show",
      }),
    ]);
    getArrStatus.mockResolvedValue({
      statuses: { "2": "downloading" },
      radarr: "unreachable",
      sonarr: "ok", overseerr: "off",
    });
    renderPage();

    // The film says Radarr is down; the show, served by a healthy Sonarr, just reports its status.
    expect(await screen.findByText(/Can.t reach Radarr/i)).toBeInTheDocument();
    expect(screen.queryByText(/Can.t reach Sonarr/i)).toBeNull();
    expect(screen.getByText("Downloading")).toBeInTheDocument();
  });

  it("calls the exclusion a blocklist on the Overseerr route", async () => {
    // The app NAME was made route-aware; the concept was not. Naming Overseerr and then calling its
    // blocklist an "import exclusion" sends the owner looking for a screen it does not have — and
    // the whole-page Radarr/Sonarr assertion cannot catch it, because the sentence contains neither
    // word and nothing else renders an excluded row on this route.
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Dune", excluded: true }),
    ]);
    getArrStatus.mockResolvedValue({
      statuses: {},
      radarr: "off",
      sonarr: "off",
      overseerr: "ok",
    });
    getSettings.mockResolvedValue({
      "requests.enabled": true,
      "requests.target": "overseerr",
      "requests.overseerr.url": "http://overseerr.test",
    });
    renderPage();

    expect(await screen.findByText(/calls it a blocklist/)).toBeTruthy();
    expect(screen.queryByText(/import exclusion/)).toBeNull();
  });

  it("still calls it an import exclusion on the Arr route", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Dune", excluded: true }),
    ]);
    getArrStatus.mockResolvedValue({
      statuses: {},
      radarr: "ok",
      sonarr: "ok",
      overseerr: "off",
    });
    getSettings.mockResolvedValue({
      "requests.enabled": true,
      "requests.radarr.url": "http://radarr.test",
    });
    renderPage();

    expect(
      await screen.findByText(/calls it an import exclusion/),
    ).toBeTruthy();
  });

  it("says a pending request is waiting for a person, not searching", async () => {
    // "Searching" is right for an Arr that is monitoring and hunting. On this route PENDING means
    // the request is sitting in Overseerr waiting for someone to approve it — the one state here
    // the owner can actually act on, so it must not read as the machine already working.
    listRequests.mockResolvedValue([candidate({ id: 1, title: "Dune" })]);
    getArrStatus.mockResolvedValue({
      statuses: { "1": "awaiting_approval" },
      radarr: "off",
      sonarr: "off",
      overseerr: "ok",
    });
    getSettings.mockResolvedValue({
      "requests.enabled": true,
      "requests.target": "overseerr",
      "requests.overseerr.url": "http://overseerr.test",
    });
    renderPage();

    expect(await screen.findByText("Waiting for approval")).toBeInTheDocument();
    expect(screen.queryByText("Searching")).toBeNull();
  });

  it("puts the remedy for a stuck status behind a button, not behind hover", async () => {
    // This is one of the two statuses an owner most needs explained. A hover-only explanation
    // does not exist on a phone, and this app is read on one.
    listRequests.mockResolvedValue([candidate({ id: 1, title: "Dune" })]);
    getArrStatus.mockResolvedValue({
      statuses: { "1": "awaiting_approval" },
      radarr: "off",
      sonarr: "off",
      overseerr: "ok",
    });
    getSettings.mockResolvedValue({
      "requests.enabled": true,
      "requests.target": "overseerr",
      "requests.overseerr.url": "http://overseerr.test",
    });
    renderPage();

    expect(await screen.findByText("Waiting for approval")).toBeInTheDocument();
    // Shut to begin with — it is an explanation, not a warning.
    expect(screen.queryByText(/Overseerr is holding it/)).toBeNull();

    await userEvent.click(screen.getByRole("button", { name: /^Why\?$/ }));

    expect(screen.getByText(/Overseerr is holding it/)).toBeInTheDocument();
    expect(screen.getByText(/Approve it there/)).toBeInTheDocument();
  });

  it("names Overseerr, never the Arrs, everywhere on that route", async () => {
    // Four strings on this page name the app: the header, the bulk button, the "already in {app}" line
    // and the sent-section heading. The assertion is deliberately the whole page, not four separate
    // lookups, so a fifth string cannot be added without it failing.
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Dune", media_type: "movie" }),
      candidate({
        id: 2,
        tmdb_id: 200,
        title: "Shogun",
        media_type: "show",
        status: "sent",
        sent_via: "overseerr",
      }),
    ]);
    getArrStatus.mockResolvedValue({
      statuses: { "1": "downloaded" },
      radarr: "off",
      sonarr: "off",
      overseerr: "ok",
    });
    getSettings.mockResolvedValue({
      "requests.enabled": true,
      "requests.target": "overseerr",
      "requests.overseerr.url": "http://overseerr.test",
    });
    renderPage();

    // BOTH tabs. The first version of this checked only the default one and passed against a
    // deliberately re-broken "Sent to Radarr & Sonarr" heading, because that heading lives on the
    // Sent tab — an absence assertion is worthless over a region the test never renders.
    expect(await screen.findByText("Dune")).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/Radarr|Sonarr/);
    expect(document.body.textContent).toMatch(/Overseerr/);

    await userEvent.click(screen.getByRole("tab", { name: /^Sent/ }));
    expect(await screen.findByText("Shogun")).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/Radarr|Sonarr/);
    expect(document.body.textContent).toMatch(/Sent to Overseerr/);
  });

  it("still names the Arrs on the default route", async () => {
    // The control. Switching the route back must restore every one of those strings.
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Dune" }),
      candidate({ id: 2, tmdb_id: 200, title: "Shogun", status: "sent", sent_via: "radarr" }),
    ]);
    getArrStatus.mockResolvedValue({
      statuses: {},
      radarr: "ok",
      sonarr: "ok",
      overseerr: "off",
    });
    getSettings.mockResolvedValue({
      "requests.enabled": true,
      "requests.radarr.url": "http://radarr.test",
    });
    renderPage();

    expect(await screen.findByText("Dune")).toBeInTheDocument();
    expect(document.body.textContent).toMatch(/Radarr/);
    expect(document.body.textContent).not.toMatch(/Overseerr/);

    await userEvent.click(screen.getByRole("tab", { name: /^Sent/ }));
    expect(await screen.findByText("Shogun")).toBeInTheDocument();
    expect(document.body.textContent).toMatch(/Sent to Radarr/);
    expect(document.body.textContent).not.toMatch(/Overseerr/);
  });

  it("blames Overseerr, not Radarr, when that is the route", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Dune", media_type: "movie" }),
      candidate({ id: 2, tmdb_id: 200, title: "Shogun", media_type: "show" }),
    ]);
    // On this route both Arr fields are always "off" — one app answers for films and shows alike.
    getArrStatus.mockResolvedValue({
      statuses: {},
      radarr: "off",
      sonarr: "off",
      overseerr: "unreachable",
    });
    renderPage();

    expect((await screen.findAllByText(/Can.t reach Overseerr/i)).length).toBe(
      2,
    );
    expect(screen.queryByText(/Can.t reach Radarr/i)).toBeNull();
  });

  it("re-asks the Arrs the moment something is sent to them", async () => {
    // Nothing invalidated this key at all, so a title you had just sent carried no badge until the
    // next poll — or, before there was a poll, until you reloaded the page.
    listRequests.mockResolvedValue([candidate({ id: 1, title: "Dune" })]);
    getArrStatus.mockResolvedValue({
      statuses: {},
      radarr: "ok",
      sonarr: "off", overseerr: "off",
    });
    renderPage();

    await screen.findByText("Dune");
    await waitFor(() => expect(getArrStatus).toHaveBeenCalled());
    const before = getArrStatus.mock.calls.length;

    await userEvent.click(screen.getByRole("checkbox", { name: /Dune/i }));
    await userEvent.click(toolbar().getByRole("button", { name: /^Send 1$/ }));

    await waitFor(() =>
      expect(getArrStatus.mock.calls.length).toBeGreaterThan(before),
    );
  });

  describe("the language chip", () => {
    async function renderWith(languageMode: string, language: string) {
      getSettings.mockResolvedValue({
        "requests.enabled": true,
        "requests.language_mode": languageMode,
        "requests.preferred_languages": ["en"],
      });
      listRequests.mockResolvedValue([
        candidate({ title: "Kaiju no Kodomo", language }),
      ]);
      renderPage();
      await screen.findByText("Kaiju no Kodomo");
    }

    // Asserted on the ELEMENT, not on a string. `languageName("")` returns "", so querying for the
    // text "Unknown" would pass even with the guard deleted — the badge would just render empty.
    const chips = () => screen.queryAllByTestId("language-chip");

    it("draws no chip on the default 'any' server", async () => {
      // The chip's job is to explain why a title is being HELD BACK. On "any" nothing is, so a chip
      // on every foreign tile would be pure noise on the shipped default.
      await renderWith("any", "ja");
      expect(chips()).toHaveLength(0);
    });

    it("draws a chip for a non-preferred language once a mode is on", async () => {
      await renderWith("prefer", "ja");
      expect(chips()).toHaveLength(1);
      expect(chips()[0]).toHaveTextContent("Japanese");
    });

    it("draws no chip for a preferred language", async () => {
      // An "English" chip on every tile of a mostly-English inbox is the noise this avoids.
      await renderWith("prefer", "en");
      expect(chips()).toHaveLength(0);
    });

    it("draws no chip when the language is unknown", async () => {
      // "" is a title queued before the column existed, or one only a non-TMDB source surfaced.
      // The empty-badge case: a string assertion here cannot tell "no chip" from "blank chip".
      await renderWith("prefer", "");
      expect(chips()).toHaveLength(0);
    });
  });
});

describe("RequestsPage — filters that drop themselves", () => {
  // A picked language or person, or the Rejected tab, is dropped once nothing is left behind it. While
  // another filter is set the same absence can be that filter's doing, so the pick has to stay.
  const pickLanguage = async (name: string) => {
    await openFilters();
    await userEvent.selectOptions(screen.getByLabelText("Language"), name);
  };

  it("keeps a picked language that another filter is hiding, so its chip can still be removed", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 1, title: "Parasite", language: "ko", rating: 7.0 }),
      candidate({ id: 2, tmdb_id: 2, title: "Dune", language: "en", rating: 8.3 }),
    ]);
    renderPage();
    await screen.findByText("Parasite");
    await pickLanguage("Korean");

    await userEvent.selectOptions(screen.getByLabelText("Rating"), "8+");

    // No Korean title clears 8+, so the language is missing from the menu, yet the pick stays.
    expect(await screen.findByText(/No waiting title clears these filters/i)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Remove the Korean language filter" })).toBeTruthy();
  });

  it("keeps a picked person that another filter is hiding", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 100, title: "Sarah Pick", wanters: ["Sarah"], rating: 5.0 }),
      candidate({ id: 2, tmdb_id: 200, title: "Mike Pick", wanters: ["Mike"], rating: 8.5 }),
    ]);
    renderPage();
    await screen.findByText("Sarah Pick");
    await pickPerson("Sarah");
    await openFilters();

    await userEvent.selectOptions(screen.getByLabelText("Rating"), "8+");

    expect(await screen.findByText(/No waiting title clears these filters/i)).toBeTruthy();

    // Sarah is still picked: lifting the rating floor brings back her title alone.
    await userEvent.selectOptions(screen.getByLabelText("Rating"), "Any");
    expect(await screen.findByText("Sarah Pick")).toBeTruthy();
    expect(screen.queryByText("Mike Pick")).toBeNull();
    expect(screen.getByRole("button", { name: "Stop filtering by Sarah" })).toBeTruthy();
  });

  it("returns to Waiting when the last rejected title is allowed again", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 1, title: "Dune", status: "pending" }),
      candidate({ id: 2, tmdb_id: 2, title: "Blocked Show", status: "rejected" }),
    ]);
    renderPage();
    await userEvent.click(await screen.findByRole("tab", { name: "Rejected (1)" }));
    expect(screen.queryByText("Dune")).toBeNull();

    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 1, title: "Dune", status: "pending" }),
      candidate({ id: 2, tmdb_id: 2, title: "Blocked Show", status: "pending" }),
    ]);
    await userEvent.click(screen.getByRole("button", { name: /Allow again/i }));

    expect(await screen.findByText("Dune")).toBeTruthy();
    expect(screen.queryByRole("tab", { name: /^Rejected/ })).toBeNull();
  });

  it("stays on Rejected when a filter, not an empty tab, hides the rejected titles", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 1, title: "Dune", status: "pending", rating: 8.5 }),
      candidate({ id: 2, tmdb_id: 2, title: "Blocked Show", status: "rejected", rating: 5.0 }),
      candidate({ id: 3, tmdb_id: 3, title: "Blocked Too", status: "rejected", rating: 5.5 }),
    ]);
    renderPage();
    await userEvent.click(await screen.findByRole("tab", { name: "Rejected (2)" }));
    await openFilters();

    await userEvent.selectOptions(screen.getByLabelText("Rating"), "8+");

    await waitFor(() => expect(screen.queryByText("Blocked Show")).toBeNull());
    expect(screen.queryByText("Dune")).toBeNull();
    expect(screen.getByRole("tab", { name: /^Rejected/ }).getAttribute("aria-selected")).toBe("true");
  });

  it("names and links the app a title was sent to, not the route chosen since", async () => {
    getSettings.mockResolvedValue({
      "requests.enabled": true,
      "requests.target": "overseerr",
      "requests.overseerr.url": "https://overseerr.example.com",
      "requests.radarr.url": "https://radarr.example.com",
    });
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 603, title: "Old Send", status: "sent", sent_via: "radarr" }),
      candidate({ id: 2, tmdb_id: 604, title: "Unrecorded Send", status: "sent" }),
    ]);
    renderPage();
    await userEvent.click(await screen.findByRole("tab", { name: "Sent (2)" }));

    expect(screen.getByText("Sent to Radarr")).toBeInTheDocument();
    await openDetails("Old Send");
    await openDetails("Unrecorded Send");
    expect(screen.getByRole("link", { name: "Open in Radarr" })).toHaveAttribute(
      "href",
      "https://radarr.example.com/movie/603",
    );
    // No record of where it went: neutral words and no link into an app that may never have had it.
    expect(screen.getByText("Sent", { selector: "div, span" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /Open in Overseerr/ })).not.toBeInTheDocument();

    await userEvent.click(screen.getAllByRole("button", { name: "Request again" })[0]!);
    expect(await screen.findByRole("dialog")).toHaveTextContent("send it to Overseerr again");
  });
});

describe("RequestsPage with Watchlist titles", () => {
  it("says what is sent without asking the owner", async () => {
    listRequests.mockResolvedValue([]);
    getSettings.mockResolvedValue({
      "requests.enabled": true,
      "requests.auto_send": true,
      "requests.watchlist_mode": "wait",
    });
    renderPage();

    expect(await screen.findByText(/Sent without asking you: the strongest titles your rows find\./)).toBeTruthy();
  });

  it("counts a row that sends by its own setting", async () => {
    listRequests.mockResolvedValue([]);
    getSettings.mockResolvedValue({ "requests.enabled": true, "requests.auto_send": false });
    listCollections.mockResolvedValueOnce([{ enabled: true, req_auto_send: true }]);
    renderPage();

    expect(await screen.findByText(/Sent without asking you: titles from 1 row with its own setting\./)).toBeVisible();
  });

  it("says why a title over the weekly limit is waiting", async () => {
    listRequests.mockResolvedValue([candidate({ id: 1, waiting_reason: "Waiting: sarah has had 2 sent this week." })]);
    renderPage();

    expect(await screen.findByText("Waiting: sarah has had 2 sent this week.")).toBeTruthy();
  });
});
