import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
import { vi } from "vitest";
import type * as ApiModule from "@/lib/api";
import { RunDetailPage } from "@/pages/run-detail";
import type { RunDetail } from "@/lib/types";

const { getRun, getUsers, getRunLog, listCollections, startRun } = vi.hoisted(() => ({
  startRun: vi.fn(),
  // The Rows tab names a row from the collections config. Unmocked, that query never settles and no
  // row finishes rendering — which looks exactly like a row needing to be expanded.
  listCollections: vi.fn(),
  getRun: vi.fn(),
  getUsers: vi.fn(),
  getRunLog: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      getRun: (id: number) => getRun(id),
      getUsers: () => getUsers(),
      listCollections: () => listCollections(),
      getRunLog: (id: number) => getRunLog(id),
      startRun: (body: unknown) => startRun(body),
    },
  };
});

// useSSE opens an EventSource; jsdom has none, so stub one. Captures registered listeners (rather
// than the setup.ts no-op default) so a test can simulate a server event and assert on the page's
// reaction — used below to prove run-detail only refetches on ITS OWN run's SSE events (issue 7.6).
export class FakeEventSource {
  static instances: FakeEventSource[] = [];
  listeners: Record<string, ((event: MessageEvent<string>) => void)[]> = {};
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  constructor() {
    FakeEventSource.instances.push(this);
  }
  addEventListener(
    type: string,
    handler: (event: MessageEvent<string>) => void,
  ) {
    (this.listeners[type] ??= []).push(handler);
  }
  close() {}
  emit(type: string, data: unknown) {
    for (const handler of this.listeners[type] ?? []) {
      handler({ data: JSON.stringify(data) } as MessageEvent<string>);
    }
  }
}
vi.stubGlobal("EventSource", FakeEventSource);

export function run(breakdown: RunDetail["users"][number]["breakdown"]): RunDetail {
  return {
    id: 2,
    shared_rows: [],
    trigger: "manual",
    status: "ok",
    started_at: "2026-07-15T04:18:00Z",
    began_at: "2026-07-15T04:18:00Z",
    finished_at: "2026-07-15T04:24:00Z",
    dry_run: false,
    stats: { users_ok: 1, users_error: 0, titles_requested: 0 },
    error: null,
    promotion_blockers: [],
    privacy: null,
    users: [
      {
        username: "Guest",
        slug: "guest",
        status: "ok",
        rows_considered: { picked: "due" },
        display_name: "Guest",
        error: null,
        reason: null,
        exa_searches: 0,
        has_trace: false,
        llm_tokens_by_step: {},
        duration_ms: 335000,
        llm_tokens: 5030,
        diff: {},
        cost: null,
        picks: [],
        breakdown,
      },
    ],
  } as RunDetail;
}

/** `query` deep-links a tab (`?tab=users`) — the same URL a person's Runs tab links to, so these
 *  tests exercise the real entry point rather than a state the UI can't reach. */
/** Open every closed row card. A person's picks live inside the row that built them, and a row with
 *  siblings starts collapsed, so a test that wants picks opens the row first.
 *
 *  `findAllByRole`, not `queryAllByRole`: the tab strip renders before the run data arrives, so a
 *  query resolves against a page with no rows yet and clicks nothing. The catch covers a run that
 *  genuinely has no rows — a real case, not a failure. */
export async function expandRows() {
  let toggles: HTMLElement[];
  try {
    toggles = await screen.findAllByRole("button", { expanded: false });
  } catch {
    return;
  }
  for (const toggle of toggles) {
    await userEvent.click(toggle);
  }
}

export function renderDetail(query = "") {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[`/runs/2${query}`]}>
        <Routes>
          <Route path="/runs/:id" element={<RunDetailPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

/** The mocks every grouped-by-library describe starts from: no people, no log, two configured rows. */
export function resetWithTwoRows() {
  getRun.mockReset();
  getUsers.mockReset();
  getRunLog.mockReset();
  getUsers.mockResolvedValue([]);
  listCollections.mockResolvedValue([
    { slug: "picked", name: "✨ {library_name} Picked for You" },
    { slug: "gems", name: "💎 Hidden Gems" },
  ]);
  getRunLog.mockResolvedValue([]);
}


export { getRun, getUsers, getRunLog, listCollections, startRun };
