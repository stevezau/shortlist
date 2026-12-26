import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it } from "vitest";

import { PersonPanel } from "@/components/runs/person-panel";
import { groupRunByRow } from "@/lib/runs/run-rows";
import type { RunDetail, RunLogEntry, RunUserResult } from "@/lib/types";
import { renderWithProviders } from "@/test/support/render-app";
import { makeEntry, makePick, makeRun, makeRunUser } from "@/test/support/run-fixtures";

const TITLES = { picked: "Picked for You", because: "Because you watched {top_seed}" };

const entry = (row_slug: string, title: string, library_key = "1") =>
  makeEntry({
    row_slug,
    row_title: row_slug === "picked" ? "Picked for You" : "Because you watched Fargo",
    library_key,
    library_title: library_key === "1" ? "Movies" : "TV Shows",
    picks: [makePick({ title })],
  });

type Options = { run?: Partial<RunDetail>; started?: boolean; userId?: number; log?: RunLogEntry[] };

function Harness({ result, run = {}, started = false, userId, log = [] }: Options & { result: RunUserResult }) {
  const [row, setRow] = useState<string | null>(null);
  const [library, setLibrary] = useState<string | null>(null);
  // Someone else was due for both rows, so both are in the run whatever this person was.
  const other = makeRunUser({ slug: "mike", rows_considered: { picked: "due", because: "due" } });
  const detail = makeRun({ users: [result, other], ...run });
  return (
    <PersonPanel
      run={detail}
      result={result}
      groups={groupRunByRow(detail, TITLES).groups}
      liveLog={log}
      started={started}
      userId={userId}
      row={row}
      onRow={setRow}
      library={library}
      onLibrary={setLibrary}
    />
  );
}

const show = (patch: Partial<RunUserResult>, options: Options = {}) =>
  renderWithProviders(<Harness result={makeRunUser(patch)} {...options} />);

describe("PersonPanel — why there is nothing to show", () => {
  it("puts a failed person's error in place of titles", () => {
    show({ status: "error", error: "TMDB 401 Unauthorized", picks: [makePick()] });

    expect(screen.getByRole("alert")).toHaveTextContent("TMDB 401 Unauthorized");
    expect(screen.getByText("Failed")).toBeInTheDocument();
    expect(screen.queryByText("Sicario")).not.toBeInTheDocument();
  });

  const running = { finished_at: null };
  it.each<[string, Partial<RunUserResult>, Options, string]>([
    ["skipped with a reason", { status: "skipped", reason: "Nothing watched yet." }, {}, "Nothing watched yet."],
    [
      "skipped without one",
      { status: "skipped" },
      {},
      "No row was due for them. Check that a per-person row is on and includes them.",
    ],
    ["a cold start", { status: "cold_start", reason: "Too little history." }, {}, "Too little history."],
    ["unchanged", {}, {}, "No changes. This person’s rows were already up to date."],
    [
      "in none of the rows",
      { rows_considered: { picked: "not_in_audience", because: "muted" } },
      {},
      "Nothing was built for them in this run.",
    ],
    ["not reached", { status: "pending" }, {}, "The run stopped before it got to them."],
    ["waiting", { status: "pending" }, { run: running }, "Waiting their turn. A few people are built at a time."],
  ])("says so when they are %s", (_, patch, options, note) => {
    show(patch, options);
    expect(screen.getByText(note)).toBeInTheDocument();
  });

  it("shows the steps of someone being built, and no cost yet", () => {
    show(
      { status: "pending", duration_ms: 5000 },
      {
        run: running,
        started: true,
        log: [{ user: "sarah", stage: "history", counts: {} } as RunLogEntry],
      },
    );

    expect(screen.getByRole("list", { name: "Sarah’s progress" })).toBeInTheDocument();
    expect(screen.queryByText(/Took/)).not.toBeInTheDocument();
  });

  it("says a write can take minutes only once their row is being written", () => {
    const line = { user: "sarah", stage: "delivering", counts: { library: "TV Shows" } } as unknown as RunLogEntry;
    show({ status: "pending" }, { run: running, started: true, log: [line] });

    expect(screen.getByText(/removing several titles from a row can take a few minutes/)).toBeInTheDocument();
    expect(screen.queryByText("Their titles show here once all their rows are built.")).not.toBeInTheDocument();
  });

  it("falls back to the one list of picks on a run recorded before per-row results", () => {
    show({ picks: [makePick()] });

    expect(screen.getByText("Sicario")).toBeInTheDocument();
    expect(screen.queryByText(/No changes/)).not.toBeInTheDocument();
  });
});

describe("PersonPanel — what they got", () => {
  const result: Partial<RunUserResult> = {
    rows_considered: { picked: "due", because: "due" },
    exclusions_skipped: ["because"],
    breakdown: [entry("picked", "Sicario"), entry("picked", "The Bear", "2"), entry("because", "Heat")],
  };

  it("switches row and library", async () => {
    show(result);
    expect(screen.getByText("Sicario")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "TV Shows" }));
    expect(screen.getByText("The Bear")).toBeInTheDocument();
    expect(screen.queryByText("Sicario")).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Because you watched Fargo" }));
    expect(screen.getByText("Heat")).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Library" })).not.toBeInTheDocument();
  });

  it("says a row set its rules aside, on that row only", async () => {
    show(result);
    expect(screen.queryByText(/rules were set aside/)).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Because you watched Fargo" }));
    expect(screen.getByText(/rules were set aside/)).toBeInTheDocument();
  });

  it("says which rows they got nothing from, and what the run cost", () => {
    show({
      rows_considered: { picked: "due", because: "not_in_audience" },
      breakdown: [entry("picked", "Sicario")],
      duration_ms: 30000,
      llm_tokens: 7788,
      exa_searches: 3,
    });

    expect(screen.getByText(/^Not in the audience for Because you watched/)).toBeInTheDocument();
    expect(screen.getByText("Took 30.0s, 7,788 AI tokens, 3 web searches")).toBeInTheDocument();
  });

  it("links to their page and to how we picked", () => {
    show({ has_trace: true }, { userId: 5 });

    expect(screen.getByRole("link", { name: "Sarah" })).toHaveAttribute("href", "/users/5");
    expect(screen.getByRole("link", { name: "How we picked" })).toHaveAttribute("href", "/runs/1/trace/5");
  });

  it.each<[string, boolean, number | undefined]>([
    ["no trace", false, 5],
    ["no page to link to", true, undefined],
  ])("offers no trace with %s", (_, has_trace, userId) => {
    show({ has_trace }, { userId });

    expect(screen.getByRole("heading", { name: /Sarah/ })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "How we picked" })).not.toBeInTheDocument();
  });
});
