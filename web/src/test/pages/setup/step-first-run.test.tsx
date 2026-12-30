import { QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router";
import { beforeEach, expect, it, vi } from "vitest";
import { StepFirstRun } from "@/pages/setup/step-first-run";
import { ApiError } from "@/lib/api";
import type * as ApiModule from "@/lib/api";
import type { SSEHandlers } from "@/lib/sse";
import { testClient } from "@/test/support/render-app";
const state = vi.hoisted(() => ({ header: vi.fn(), run: undefined as unknown, start: vi.fn(), handlers: {} as SSEHandlers, refetch: vi.fn(), useRun: vi.fn(), usersUnread: false, kid: false, rows: [] as object[], person: {} as object, settings: {} as object, plan: null as object | null }));
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof ApiModule>()),
  api: { startRun: (body: unknown) => state.start(body), listCollections: async () => state.rows },
}));
vi.mock("@/lib/queries", () => ({
  useSettings: () => ({ data: state.settings }),
  usePlans: () => ({ data: { plan: state.plan } }),
  useUsers: () => ({ data: state.usersUnread ? undefined : [
    { id: 1, slug: "sam", username: "sam", display_name: "Sam", enabled: true, ...state.person },
    ...(state.kid ? [{ id: 2, slug: "kid", username: "kid", display_name: "Kid", enabled: true, restricted: true, restriction_profile: "older_kid" }] : []),
  ] }),
  useRun: (id: number, enabled: boolean) => {
    state.useRun(id, enabled);
    return { data: state.run, refetch: state.refetch };
  },
}));
vi.mock("@/lib/sse", () => ({ useSSE: (handlers: SSEHandlers) => { state.handlers = handlers; } }));
function Location() {
  return <span data-testid="location">{useLocation().pathname}</span>;
}
function mount(id?: number) {
  const update = vi.fn();
  render(<QueryClientProvider client={testClient()}><MemoryRouter><StepFirstRun data={{ first_run_id: id }} update={update} next={vi.fn()} complete={vi.fn()} setHeader={state.header} /></MemoryRouter></QueryClientProvider>);
  return update;
}
beforeEach(() => { state.header.mockReset(); state.run = undefined; state.start.mockReset(); state.refetch.mockReset(); state.useRun.mockReset(); state.usersUnread = false; state.kid = false; state.person = {}; state.settings = {}; state.plan = null; state.rows = [{ id: 1, enabled: true, theme_mode: "fixed" }]; });
it("resumes the recorded run after reload and preserves each person's skipped result", () => {
  state.run = { id: 42, status: "ok", users: [{ slug: "sam", status: "skipped", picks: [], reason: "No row was due" }] };
  mount(42);
  expect(state.useRun).toHaveBeenLastCalledWith(42, true);
  expect(screen.queryByRole("button", { name: "Build my rows" })).not.toBeInTheDocument();
  expect(screen.getByText(/skipped: no row was due/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Go to dashboard" })).toBeInTheDocument();
  expect(state.header).toHaveBeenLastCalledWith(expect.objectContaining({ title: "First run complete" }));
  expect(state.header).not.toHaveBeenCalledWith(expect.objectContaining({ title: "Your rows are on Plex" }));
});
it("asks for a run of everything when no row is an AI row", async () => {
  state.start.mockResolvedValue({ run_id: 42 });
  mount();
  await userEvent.click(screen.getByRole("button", { name: "Build my rows" }));
  await waitFor(() => expect(state.start).toHaveBeenCalledWith({}));
});
it("names every row that is on when one is an AI row, so the run makes its list", async () => {
  state.start.mockResolvedValue({ run_id: 42 });
  state.rows = [{ id: 1, enabled: true, theme_mode: "fixed" }, { id: 2, enabled: false }, { id: 3, enabled: true, theme_mode: "agent" }];
  mount();
  await userEvent.click(screen.getByRole("button", { name: "Build my rows" }));
  await waitFor(() => expect(state.start).toHaveBeenCalledWith({ collection_ids: [1, 3] }));
});
it("counts only the people who will get a row, and says when rows update after that", () => {
  state.kid = true;
  mount();
  expect(screen.getByText("1 person gets a row")).toBeInTheDocument();
  expect(screen.getByText(/Shortlist looks for new titles every night at 3:30 AM/)).toBeInTheDocument();
});
it("shows a person who hasn't been built yet as waiting, not as built with no titles", () => {
  state.run = { id: 42, status: "running", users: [{ slug: "sam", status: "pending", picks: [] }] };
  mount(42);
  expect(screen.getByText(/^queued/)).toBeInTheDocument();
  expect(screen.queryByText(/0 picks/)).toBeNull();
});
it("leaves the row's internal name out of the live line", () => {
  mount(42);
  act(() => state.handlers.onRunUserStage?.({ seq: 1, run_id: 42, user: "sam", stage: "delivering", counts: { row: "picked", library: "Movies", items: 20 } }));
  expect(screen.getByText(/Movies/)).toBeInTheDocument();
  expect(screen.queryByText(/picked/)).toBeNull();
});
it("ignores completion events belonging to another run", () => {
  mount(42);
  act(() => state.handlers.onRunFinished?.({ run_id: 99, status: "ok" }));
  // The finished title goes to the wizard's header, never into this step's own text.
  expect(state.header.mock.calls.every(([header]) => header === null)).toBe(true);
  expect(state.refetch).not.toHaveBeenCalled();
});
it("reads the run again and replaces the header when its own run finishes", () => {
  mount(42);
  act(() => state.handlers.onRunFinished?.({ run_id: 42, status: "ok" }));
  expect(state.refetch).toHaveBeenCalledTimes(1);
  expect(state.header).toHaveBeenLastCalledWith(expect.objectContaining({ title: "First run complete" }));
});
it("shows why a failed run failed and still lets setup finish", () => {
  state.run = { id: 42, status: "error", error: "Plex refused the write", users: [] };
  mount(42);
  expect(screen.getByText("Plex refused the write")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Finish setup anyway" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Open Rows" })).not.toBeInTheDocument();
  expect(state.header).toHaveBeenLastCalledWith(expect.objectContaining({ title: "The run needs attention" }));
});
it("says a stopped run stopped, without claiming who stopped it or that its rows are live", () => {
  state.run = { id: 42, status: "aborted", users: [] };
  mount(42);
  expect(screen.getByRole("button", { name: "Go to dashboard" })).toBeInTheDocument();
  expect(state.header).toHaveBeenLastCalledWith(
    expect.objectContaining({
      title: "The run stopped before it finished",
      why: "Some rows may not be on Home yet. Run again to finish them.",
      badge: { text: "Stopped", variant: "warning" },
    }),
  );
});
it("records the run identity immediately after start so reload cannot offer a duplicate build", async () => {
  state.start.mockResolvedValue({ run_id: 43 });
  const update = mount();
  expect(state.useRun).toHaveBeenLastCalledWith(0, false);
  await userEvent.click(screen.getByRole("button", { name: "Build my rows" }));
  await waitFor(() => expect(update).toHaveBeenCalledWith({ first_run_id: 43 }));
});

it("restores a built person's measured pick count after reload", () => {
  state.run = { id: 42, status: "ok", users: [{ slug: "sam", status: "ok", picks: [{ id: 1 }, { id: 2 }], duration_ms: 2000, reason: null }] };
  mount(42);
  expect(screen.getByText("row built: 2 picks in 2s")).toBeInTheDocument();
});

it("counts a single built pick in the singular", () => {
  state.run = { id: 42, status: "ok", users: [{ slug: "sam", status: "ok", picks: [{ id: 1 }], reason: null }] };
  mount(42);
  expect(screen.getByText("row built: 1 pick")).toBeInTheDocument();
});

it("describes cold-start picks without claiming they were delivered", () => {
  state.run = { id: 42, status: "ok", users: [{ slug: "sam", status: "cold_start", picks: [{ id: 1 }], reason: null }] };
  mount(42);
  expect(screen.getByText("row built from popular titles: 1 pick")).toBeInTheDocument();
  act(() => state.handlers.onRunUserStage?.({ run_id: 42, seq: 1, user: "sam", stage: "done", counts: { picks: 1 } }));
  expect(state.header).toHaveBeenLastCalledWith(expect.objectContaining({ title: "First run complete" }));
  expect(state.header).not.toHaveBeenCalledWith(expect.objectContaining({ title: "Your rows are on Plex" }));
});

it("says why someone new got no row instead of counting picks", () => {
  const reason = "“Because you watched {top_seed}” was not built in Movies because its name needs something they have watched.";
  state.run = { id: 42, status: "ok", users: [{ slug: "sam", status: "cold_start", picks: [], reason }] };
  mount(42);
  expect(screen.getByText(reason)).toBeInTheDocument();
  expect(screen.queryByText(/row built from popular titles/)).toBeNull();
});

it("claims live rows only when the recorded result contains delivered or retained titles", () => {
  state.run = { id: 42, status: "ok", users: [{ slug: "sam", status: "cold_start", picks: [{ id: 1 }], diff: { added: ["A film"] } }] };
  mount(42);
  expect(state.header).toHaveBeenLastCalledWith(expect.objectContaining({ title: "Your rows are on Plex", stepLabel: "Step 7 of 7", badge: { text: "OK", variant: "success" } }));
});

it("names a row for everyone that wasn't built, and why, beside the rows that were", () => {
  state.run = {
    id: 42, status: "ok",
    users: [{ slug: "sam", status: "ok", picks: [{ id: 1 }], diff: { added: ["A film"] } }],
    shared_rows: [
      { collection_slug: "ai", row_title: "Rainy Days", status: "skipped", reason: "The AI stopped without building a row.", error: null },
      { collection_slug: "popular", row_title: "Popular", status: "ok", reason: null, error: null, diff: { added: ["A film"] } },
    ],
  };
  mount(42);
  expect(screen.getByText(/wasn’t built/)).toHaveTextContent("“Rainy Days” wasn’t built. The AI stopped without building a row.");
  expect(screen.queryByText(/“Popular”/)).not.toBeInTheDocument();
});

it.each([
  ["promote: NotFound: (404) not_found", "“Popular” had a problem. Plex didn’t put this row on Home. The full error says why."],
  ["KeyError: 'ratingKey'", "“Popular” had a problem. Couldn’t build this shared row. See the log for the error."],
])("says what went wrong with a row for everyone: %s", (error, line) => {
  state.run = {
    id: 42, status: "error", error: null, users: [],
    shared_rows: [{ collection_slug: "popular", row_title: "Popular", status: "error", reason: null, error, diff: { added: ["A film"] } }],
  };
  mount(42);
  expect(screen.getByText(/had a problem/)).toHaveTextContent(line);
});

it("says who will get a row before the run, with no invented time estimate", () => {
  mount();
  expect(screen.getByText("1 person gets a row")).toBeInTheDocument();
  expect(screen.getByText("Show names").closest("details")).not.toHaveAttribute("open");
  expect(screen.getByText("Sam")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Build my rows" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /Skip for now/ })).toBeInTheDocument();
  expect(screen.queryByText(/minutes|seconds/)).not.toBeInTheDocument();
});

it("shows a poster strip of each built person's picks once the run is finished", () => {
  state.run = {
    id: 42, status: "ok",
    users: [{ slug: "sam", status: "ok", picks: [{ rank: 1, rating_key: 11 }, { rank: 2, rating_key: 12 }], diff: { added: ["A film"] } }],
  };
  mount(42);
  expect(screen.getByTestId("picks-sam").querySelectorAll("img")).toHaveLength(2);
});
it.each([
  ["promote: NotFound: (404) not_found", "failed. Plex didn’t put this row on Home. The full error says why. See the Runs page."],
  ["KeyError: 'ratingKey'", "failed. Details are on the Runs page."],
])("says why a person's row failed once the run is over: %s", (error, line) => {
  state.run = { id: 42, status: "error", error: null, users: [{ slug: "sam", status: "error", error, picks: [{ rank: 1, rating_key: 11 }] }] };
  mount(42);
  expect(screen.getByText(line)).toBeInTheDocument();
  expect(screen.queryByText(/^row built/)).toBeNull();
});

it("replaces the unrecorded-person line with a one-line privacy note and a fix link", () => {
  state.run = {
    id: 42, status: "ok", began_at: "2026-10-09T10:00:00Z", finished_at: "2026-10-09T10:00:41Z",
    privacy: { can_see_others: ["sam"] },
    users: [{ slug: "other", username: "other", status: "ok", picks: [{ rank: 1, rating_key: 1 }], diff: { added: ["A"] } }],
  };
  mount(42);
  expect(screen.queryByText(/not recorded for this person/)).not.toBeInTheDocument();
  expect(screen.getByText("no row. See the privacy note below.")).toBeInTheDocument();
  expect(screen.getByTestId("first-run-privacy")).toHaveTextContent("Sam");
  expect(screen.getByRole("button", { name: /Fix in Privacy/ })).toBeInTheDocument();
  expect(state.header).toHaveBeenLastCalledWith(expect.objectContaining({ why: expect.stringContaining("Built for 1 person in 41 seconds.") }));
});

const OK_RUN = { id: 42, status: "ok", users: [{ slug: "sam", username: "sam", display_name: "Sam", status: "ok", picks: [{ rank: 1, rating_key: 1 }], diff: { added: ["A"] } }] };

it("warns on the badge and in the callout when Plex is not applying the hide rules", () => {
  state.run = { ...OK_RUN, privacy: { can_see_others: [], unreadable_filters: [], filters_not_enforced: ["sam"] } };
  mount(42);
  expect(screen.getByTestId("first-run-privacy")).toHaveTextContent("Plex isn’t applying the share filter on Sam");
  expect(state.header).toHaveBeenLastCalledWith(expect.objectContaining({ badge: { text: "OK, 1 warning", variant: "warning" } }));
});

it("names an account whose hide rules could not be saved or checked", () => {
  state.run = { ...OK_RUN, privacy: { can_see_others: [], write_failed: ["sam"], unchecked: ["pat"] } };
  mount(42);
  const note = screen.getByTestId("first-run-privacy");
  expect(note).toHaveTextContent("Couldn’t save share filters for Sam");
  expect(note).toHaveTextContent("Couldn’t check what pat can see");
  expect(state.header).toHaveBeenLastCalledWith(expect.objectContaining({ badge: { text: "OK, 2 warnings", variant: "warning" } }));
});

it("names the run's own people by display name when the users list could not be read", () => {
  state.usersUnread = true;
  state.run = { ...OK_RUN, privacy: { can_see_others: [], write_failed: ["sam"], unchecked: [] } };
  mount(42);
  expect(screen.getByTestId("first-run-privacy")).toHaveTextContent("Couldn’t save share filters for Sam");
});

it("keeps the success badge and shows no privacy note when nothing was flagged", () => {
  state.run = { ...OK_RUN, privacy: { can_see_others: [], unreadable_filters: [], filters_not_enforced: [], write_failed: [], unchecked: [] } };
  mount(42);
  expect(screen.queryByTestId("first-run-privacy")).not.toBeInTheDocument();
  expect(state.header).toHaveBeenLastCalledWith(expect.objectContaining({ badge: { text: "OK", variant: "success" } }));
});

it("says why setup could not be finished, and stays on the step", async () => {
  state.run = OK_RUN;
  const complete = vi.fn().mockRejectedValue(new Error("No people are synced yet."));
  render(<QueryClientProvider client={testClient()}><MemoryRouter initialEntries={["/setup"]}><StepFirstRun data={{ first_run_id: 42 }} update={vi.fn()} next={vi.fn()} complete={complete} setHeader={state.header} /><Location /></MemoryRouter></QueryClientProvider>);

  await userEvent.click(screen.getByRole("button", { name: "Open Rows" }));

  expect(await screen.findByRole("alert")).toHaveTextContent("Couldn’t finish setup. Try again.");
  expect(screen.getByTestId("location")).toHaveTextContent("/setup");
});

it.each([
  ["error", "Finish setup anyway"],
  ["aborted", "Go to dashboard"],
])("offers to run again after a first run that ended %s", async (status, finishLabel) => {
  state.run = { id: 42, status, users: [] };
  state.start.mockResolvedValue({ run_id: 43 });
  const update = mount(42);
  expect(screen.getByRole("button", { name: finishLabel })).toBeInTheDocument();

  await userEvent.click(screen.getByRole("button", { name: "Run again" }));

  await waitFor(() => expect(update).toHaveBeenCalledWith({ first_run_id: 43 }));
});

it("says why running again was refused", async () => {
  state.run = { id: 42, status: "error", users: [] };
  state.start.mockRejectedValue(new ApiError(409, "Another run is already going."));
  mount(42);

  await userEvent.click(screen.getByRole("button", { name: "Run again" }));

  expect(await screen.findByRole("alert")).toHaveTextContent("Another run is already going.");
});

it("does not offer to run again after a first run that finished", () => {
  state.run = { id: 42, status: "ok", users: [] };
  mount(42);
  expect(screen.getByRole("button", { name: "Go to dashboard" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Run again" })).not.toBeInTheDocument();
});

it("shows a film once when two libraries hold a copy of it", () => {
  const film = { title: "Heat", year: 1995 };
  state.run = {
    id: 42, status: "ok",
    users: [{ slug: "sam", status: "ok", picks: [{ ...film, rank: 1, rating_key: 11 }, { ...film, rank: 1, rating_key: 91 }, { title: "Heat", year: 1986, rank: 2, rating_key: 12 }], diff: { added: ["Heat"] } }],
  };
  mount(42);
  expect(screen.getByTestId("picks-sam").querySelectorAll("img")).toHaveLength(2);
});

it("shows a title once when it is in several of a person's rows", () => {
  state.run = {
    id: 42, status: "ok",
    users: [{ slug: "sam", status: "ok", picks: [{ rank: 1, rating_key: 11 }, { rank: 1, rating_key: 11 }, { rank: 2, rating_key: 12 }], diff: { added: ["A film"] } }],
  };
  mount(42);
  expect(screen.getByTestId("picks-sam").querySelectorAll("img")).toHaveLength(2);
});

it("puts Go to dashboard above everyone's results, which can be many screens long", () => {
  state.run = { id: 42, status: "ok", users: [{ slug: "sam", status: "ok", picks: [{ rank: 1, rating_key: 11 }], diff: { added: ["A film"] } }] };
  mount(42);
  const button = screen.getByRole("button", { name: "Go to dashboard" });
  expect(button.compareDocumentPosition(screen.getByTestId("picks-sam"))).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
});

it.each([
  ["everyone else", {}, "ok", /Each person sees their rows/, false],
  ["the only account", { user_type: "owner" }, "ok", /You see your rows on your Home screen/, false],
  ["someone skipped", {}, "skipped", /Each person sees their rows/, true],
])("says where the rows are, for %s", (_who, person, status, where, skipped) => {
  state.person = person;
  state.run = { id: 42, status: "ok", users: [{ slug: "sam", status, picks: [], diff: { added: ["A film"] } }] };
  mount(42);
  const { why } = state.header.mock.lastCall![0] as { why: string };
  expect(why).toMatch(where);
  expect(why.includes("Skipped people are listed")).toBe(skipped);
});

it("offers no build when nobody is switched on", () => {
  state.person = { enabled: false };
  mount();
  expect(screen.getByText("No one is switched on yet")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Build my rows" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Skip for now" })).toBeEnabled();
});

const results = () => screen.getByText("What each person got").closest("details")!;

it("offers what to do next, and each button finishes setup and goes there", async () => {
  state.run = { id: 42, status: "ok", users: [] };
  const complete = vi.fn().mockResolvedValue(undefined);
  render(<QueryClientProvider client={testClient()}><MemoryRouter><StepFirstRun data={{ first_run_id: 42 }} update={vi.fn()} next={vi.fn()} complete={complete} setHeader={state.header} /></MemoryRouter></QueryClientProvider>);

  expect(screen.getByRole("heading", { name: "Good things to do next" })).toBeInTheDocument();
  for (const name of ["Open Rows", "Set up requests", "Connect an AI"]) {
    await userEvent.click(screen.getByRole("button", { name }));
  }
  expect(complete.mock.calls.map(([to]) => to)).toEqual(["/rows", "/settings/requests#requests", "/settings/connections#connections-ai"]);
});

it.each([
  ["a provider", { "curator.provider": "openai" }, null],
  ["an AI plan", { "curator.provider": "plan" }, { connected: true }],
])("does not suggest connecting an AI with %s already", (_, settings, plan) => {
  state.run = { id: 42, status: "ok", users: [] };
  state.settings = settings;
  state.plan = plan;
  mount(42);
  expect(screen.getByRole("button", { name: "Open Rows" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Connect an AI" })).not.toBeInTheDocument();
});

it.each([
  ["ok", {}, false],
  ["error", {}, true],
  ["aborted", {}, true],
  ["ok", { privacy: { can_see_others: [], unreadable_filters: [], filters_not_enforced: [], unchecked: [], write_failed: ["sam"], left_alone: [] } }, false],
])("folds what each person got after a run that ended %s %o: open %s", (status, extra, open) => {
  state.run = { id: 42, status, users: [], ...extra };
  mount(42);
  expect(results().open).toBe(open);
});

it("folds nothing and suggests nothing while the run is going", () => {
  state.run = { id: 42, status: "running", users: [] };
  mount(42);
  expect(screen.queryByText("What each person got")).not.toBeInTheDocument();
  expect(screen.queryByText("Good things to do next")).not.toBeInTheDocument();
});
