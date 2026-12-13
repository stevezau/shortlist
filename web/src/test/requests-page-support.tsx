import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { vi } from "vitest";
import type { AcquisitionClaim, RequestCandidate, RequestListParams, RequestPage, RequestSendResult, User } from "@/lib/types";
import { RequestsPage } from "@/pages/requests";
import { makeUser } from "@/test/user-fixtures";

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
  getArrStatus: vi.fn((): Promise<unknown> =>
    Promise.resolve({ statuses: {}, radarr: "off", sonarr: "off" }),
  ),
  listAcquisitionClaims: vi.fn(() => Promise.resolve({ items: [] as AcquisitionClaim[], next_offset: null })),
  releaseAcquisitionClaim: vi.fn((_id: number, _token: string, _status: string) => Promise.resolve({ id: 1, status: "released" })),
}));

vi.mock("@/lib/api", () => ({
  apiErrorMessage: (_error: unknown, fallback: string) => fallback,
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
    releaseAcquisitionClaim: (id: number, token: string, status: string) => releaseAcquisitionClaim(id, token, status),
  },
}));

export type Served = RequestPage & { ids: number[] };

/** A stand-in for the server's filtering, sorting, paging and facets, so the page can be driven by what it
 *  sends. The real thing is tested in `tests/integration/test_api_requests.py`. */
export function serveInbox(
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
  const onTab = rows.filter((r) => r.status === status);
  const count = (s: string) => rows.filter((r) => r.status === s && passes(r, "")).length;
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
    counts: { pending: count("pending"), sent: count("sent"), rejected: count("rejected") },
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
export function person(username: string, displayName: string): User {
  return makeUser({ id: username.length, username, slug: username, display_name: displayName });
}

export function candidate(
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
    excluded: false,
    arr_slug: null,
    updated_at: null,
    ...overrides,
  };
}

export function renderPage(initialEntry = "/requests") {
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
export async function pickPerson(name: string) {
  await userEvent.click(screen.getByRole("combobox", { name: /who wanted them/i }));
  await userEvent.click(
    await screen.findByRole("option", { name: new RegExp(`^${name},`) }),
  );
}

/** Open the Filters panel, where the rating and vote floors live. Idempotent: a panel already open
 *  (a filter is set) stays open. */
export async function openFilters() {
  const button = screen.getByRole("button", { name: /^Filters/ });
  if (button.getAttribute("aria-expanded") !== "true") await userEvent.click(button);
}

/** The bulk toolbar, which acts on the ticked rows. Every action name it carries — Send, Delete,
 *  Reject — also appears on each card's own button group, so an unscoped `getByRole("button", …)`
 *  is ambiguous the moment a second title is on screen. Scope to the group that is under test. */
export function toolbar() {
  return within(
    screen.getByRole("group", { name: "Actions for the selected titles" }),
  );
}

/** The action group on one card, which acts on that title alone. */
export function rowActions(title: string) {
  const group = screen.getByRole("group", { name: `Actions for ${title}` });
  const menu = group.querySelector("details");
  if (menu) menu.open = true;
  return within(group);
}

export function resetRequestsPage() {
  listRequests.mockReset();
  listRequestsPage.mockClear();
  listRequestIds.mockClear();
  sendRequests.mockClear();
  rejectRequests.mockClear();
  deleteRequests.mockClear();
  restoreRequests.mockClear();
  clearRequests.mockClear();
  requestAgain.mockClear();
  getSettings.mockResolvedValue({ "requests.enabled": true });
  getUsers.mockResolvedValue([]);
  getArrStatus.mockReset();
  getArrStatus.mockResolvedValue({
    statuses: {},
    radarr: "off",
    sonarr: "off",
  });
  listAcquisitionClaims.mockReset();
  listAcquisitionClaims.mockResolvedValue({ items: [], next_offset: null });
  releaseAcquisitionClaim.mockReset();
  releaseAcquisitionClaim.mockResolvedValue({ id: 1, status: "released" });
}

export {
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
  releaseAcquisitionClaim,
};
