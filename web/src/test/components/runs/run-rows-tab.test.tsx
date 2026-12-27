import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";

import { RunRowsTab } from "@/components/runs/run-rows-tab";
import { groupRunByRow } from "@/lib/runs/run-rows";
import type { RunDetail, RunSharedRowResult, RunUserResult } from "@/lib/types";
import { renderWithProviders } from "@/test/support/render-app";
import { makeEntry, makePick, makeRun, person } from "@/test/support/run-fixtures";

const TITLES = {
  picked: "✨ {library_name} Picked for You",
  because: "🎯 Because you watched {top_seed}",
  seasonal: "{season} on Home Server",
  popular: "👥 Popular on Home Server",
};

const picker = (slug: string, patch: Partial<RunUserResult> = {}) =>
  person(slug, { rows_considered: { picked: "due" }, ...patch });

const delivered = (row_slug: string, added: string[] = []) => makeEntry({ row_slug, added });

const sharedRow = (patch: Partial<RunSharedRowResult> = {}): RunSharedRowResult => ({
  collection_slug: "popular",
  row_title: TITLES.popular,
  status: "ok",
  error: null,
  shareable_error: null,
  reason: null,
  duration_ms: 100,
  llm_tokens: 0,
  llm_tokens_by_step: {},
  exa_searches: 0,
  has_trace: false,
  diff: {},
  picks: [],
  breakdown: [makeEntry({ row_slug: "popular", picks: [makePick({ title: "Dune" })] })],
  ...patch,
});

type Options = { open?: string; notPrivate?: string[]; paused?: boolean; onOpen?: (slug: string | null) => void };

/** Holds the open row the way the page does. */
function Tab({ run, open: initial, notPrivate = [], paused = false, onOpen }: Options & { run: RunDetail }) {
  const [open, setOpen] = useState<string | null>(initial ?? null);
  return (
    <RunRowsTab
      run={run}
      view={groupRunByRow(run, TITLES)}
      open={open}
      onOpen={(slug) => {
        onOpen?.(slug);
        setOpen(slug);
      }}
      notPrivate={new Set(notPrivate)}
      paused={paused}
    />
  );
}
const show = (patch: Partial<RunDetail>, options: Options = {}) =>
  renderWithProviders(<Tab run={makeRun({ id: 41, ...patch })} {...options} />);

const line = (name: RegExp) => screen.getByRole("button", { name });
const linkNames = () => screen.getAllByRole("link").map((link) => link.textContent);

const twoRows = [
  picker("sarah", {
    rows_considered: { picked: "due", because: "due" },
    breakdown: [delivered("picked", ["Sicario", "Heat"]), delivered("because")],
  }),
];

describe("RunRowsTab — one line per row", () => {
  it("names a shared seasonal row by what it was called this time", () => {
    show({
      shared_rows: [
        sharedRow({
          collection_slug: "seasonal",
          row_title: "Halloween on Home Server",
          breakdown: [makeEntry({ row_slug: "seasonal", row_title: "Halloween on Home Server" })],
        }),
      ],
    });

    expect(line(/Halloween on Home Server/)).toHaveTextContent("Shared");
  });

  it("says who each closed row was built for and what was new, and opens one row at a time", async () => {
    show({ users: twoRows });

    expect(line(/Picked for You/)).toHaveTextContent("1 person, in Movies");
    expect(line(/Picked for You/)).toHaveTextContent("2 new");
    expect(line(/Because you watched/)).not.toHaveTextContent(/\d new/);
    expect(screen.queryByRole("link")).not.toBeInTheDocument();

    await userEvent.click(line(/Picked for You/));
    expect(line(/Picked for You/)).toHaveAttribute("aria-expanded", "true");
    await userEvent.click(line(/Because you watched/));
    expect(line(/Picked for You/)).toHaveAttribute("aria-expanded", "false");
    expect(line(/Because you watched/)).toHaveAttribute("aria-expanded", "true");
  });

  it("reads a per-person placeholder as words, and leaves the library to the line below", () => {
    show({ users: twoRows });

    expect(line(/Because you watched/)).toHaveTextContent("Because you watched each person’s latest watch");
    expect(line(/Picked for You/)).not.toHaveTextContent(/each library|\{/);
  });

  it("shows the row it is told is open, and asks for another or none on a click", async () => {
    const onOpen = vi.fn();
    show({ users: twoRows }, { open: "because", onOpen });

    expect(line(/Because you watched/)).toHaveAttribute("aria-expanded", "true");
    expect(line(/Picked for You/)).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(line(/Picked for You/));
    expect(onOpen).toHaveBeenLastCalledWith("picked");
    await userEvent.click(line(/Picked for You/));
    expect(onOpen).toHaveBeenLastCalledWith(null);
  });

  it("counts failures on each closed row", () => {
    show({
      users: [
        ...twoRows,
        picker("mike", { rows_considered: { picked: "due", because: "due" }, status: "error", error: "Write failed" }),
      ],
    });

    for (const name of [/Picked for You/, /Because you watched/]) expect(line(name)).toHaveTextContent("1 failed");
  });

  it("counts and marks who is not private, only among the people the row is for", () => {
    show(
      {
        users: [
          picker("sarah", { breakdown: [delivered("picked")] }),
          picker("mike", { breakdown: [delivered("picked")] }),
          picker("jess", { status: "skipped", rows_considered: { picked: "muted" } }),
        ],
      },
      { open: "picked", notPrivate: ["mike", "jess"] },
    );

    expect(line(/Picked for You/)).toHaveTextContent("1 not private");
    expect(screen.getByRole("link", { name: /mike/ })).toHaveTextContent("not private");
    expect(screen.getByRole("link", { name: /sarah/ })).not.toHaveTextContent("not private");
  });

  it("lists an open row's people, failures first, and how many it leaves out", () => {
    show(
      {
        users: [
          picker("sarah", { breakdown: [delivered("picked", ["Sicario"])] }),
          picker("mike", { status: "error", error: "Write failed" }),
          picker("jess"),
          picker("amy", { status: "skipped", rows_considered: { picked: "muted" } }),
          picker("zoe", { status: "skipped", rows_considered: { picked: "not_in_audience" } }),
        ],
      },
      { open: "picked" },
    );

    expect(linkNames()).toEqual(["mikeFailed", "jessNot built", "sarah1 new"]);
    expect(screen.getByRole("link", { name: /sarah/ })).toHaveAttribute(
      "href",
      "/?tab=people&user=sarah&row=picked",
    );
    expect(screen.getByText("Muted for 1 person. 1 person isn’t in its audience.")).toBeInTheDocument();
  });

  it("says why nothing was built for someone", () => {
    show({ users: [picker("mike", { empty_reasons: { picked: "no_movies" } })] }, { open: "picked" });

    expect(linkNames()).toEqual(["mikeNot built: no films watched"]);
  });

  it("says nobody got a row whose only people were left out or never reached", () => {
    show({
      status: "aborted",
      users: [
        picker("amy", { status: "skipped", rows_considered: { picked: "muted" } }),
        picker("sarah", { status: "pending", rows_considered: {} }),
      ],
      stats: { expected_rows: [{ slug: "picked", title: TITLES.picked, build: "per_person" }] } as never,
    }, { open: "picked" });

    expect(screen.getByText("Nobody got this row.")).toBeInTheDocument();
    expect(screen.getByText("Muted for 1 person.")).toBeInTheDocument();
  });

  it("offers nothing to open until someone has been built for", () => {
    show({
      finished_at: null,
      users: [picker("sarah", { status: "pending", rows_considered: {} })],
      stats: { expected_rows: [{ slug: "picked", title: TITLES.picked, build: "per_person" }] } as never,
    });

    expect(screen.getByText("Waiting to start")).toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("names the rows left out of the run, and which of them were out of season", () => {
    show({ users: [picker("sarah", { rows_considered: { picked: "due", because: "out_of_season" } })] });

    expect(screen.getByText(/Not in this run:/)).toHaveTextContent("🎯 Because you watched … (out of season)");
  });
});

describe("RunRowsTab — a shared row", () => {
  const shared = (patch: Partial<RunSharedRowResult> = {}) =>
    show({ users: [], shared_rows: [sharedRow(patch)] }, { open: "popular" });

  it("shows its titles and its trace, with nobody to pick", () => {
    shared({ has_trace: true });

    expect(line(/Popular on Home Server/)).toHaveTextContent("Shared, in Movies");
    expect(screen.getByText("Dune")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "How we picked" })).toHaveAttribute("href", "/runs/41/trace/row/popular");
    expect(screen.queryByRole("group", { name: "Library" })).not.toBeInTheDocument();
  });

  it("counts its new titles on its line", () => {
    shared({ breakdown: [makeEntry({ added: ["Dune"], picks: [makePick({ title: "Dune" })] })] });

    expect(line(/Popular/)).toHaveTextContent("1 new");
  });

  it("shows the titles of a run that did not record them by library", () => {
    shared({ breakdown: [], picks: [makePick({ title: "Heat" })] });

    expect(screen.getByText("Heat")).toBeInTheDocument();
  });

  it("switches between libraries", async () => {
    shared({
      breakdown: [
        makeEntry({ picks: [makePick({ title: "Dune" })] }),
        makeEntry({ library_key: "2", library_title: "TV Shows", picks: [makePick({ title: "The Bear" })] }),
      ],
    });

    await userEvent.click(screen.getByRole("button", { name: "TV Shows" }));

    expect(screen.getByText("The Bear")).toBeInTheDocument();
    expect(screen.queryByText("Dune")).not.toBeInTheDocument();
  });

  it("notes a removed duplicate quietly, never as a deleted row", () => {
    shared({
      breakdown: [makeEntry({ picks: [makePick()], duplicates_removed: [TITLES.popular] })],
    });

    expect(screen.getByText("Removed a duplicate copy of this row.")).toBeInTheDocument();
    expect(screen.queryByText(/deleted/i)).not.toBeInTheDocument();
  });

  it("explains a failure in words, with the raw text and a copy button", () => {
    shared({ status: "error", error: "KeyError: 'ratingKey'", breakdown: [] });

    expect(line(/Popular/)).toHaveTextContent("Failed");
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("Couldn’t build this shared row. See the log for the error.");
    expect(alert).toHaveTextContent("KeyError: 'ratingKey'");
    expect(within(alert).getByRole("button", { name: "Copy for GitHub issue" })).toBeInTheDocument();
    expect(screen.queryByText("This row got no titles.")).not.toBeInTheDocument();
  });

  it("gives the reason it built nothing", () => {
    shared({ status: "skipped", reason: "Not enough overlapping viewing.", breakdown: [] });

    expect(screen.getByText("Not enough overlapping viewing.")).toBeInTheDocument();
    expect(screen.queryByText("This row got no titles.")).not.toBeInTheDocument();
  });

  it("says it builds last, with nothing to open, until it has", () => {
    show({
      finished_at: null,
      users: [],
      stats: { expected_rows: [{ slug: "popular", title: TITLES.popular, build: "shared" }] } as never,
    });

    expect(screen.getByText("Shared, builds after everyone’s own rows")).toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });
});

describe("RunRowsTab — a run with no rows", () => {
  it.each<[string, Partial<RunDetail>, string]>([
    ["queued or starting", { finished_at: null }, "Getting ready…"],
    ["failed at the start", { status: "error", error: "No Plex" }, "This run stopped before it recorded any rows"],
    ["cancelled", { status: "aborted" }, "This run was stopped before it built any rows"],
    ["finished with no rows", {}, "This run built no rows"],
  ])("says why when it is %s", (_, patch, title) => {
    show(patch);
    expect(screen.getByText(title)).toBeInTheDocument();
  });

  it("says everyone is paused when they are", () => {
    show({}, { paused: true });
    expect(screen.getByText(/Everyone is paused now\. Press Resume all/)).toBeInTheDocument();
  });

  it("keeps an older run's own reason while everyone is paused", () => {
    show({ users: [picker("sarah", { rows_considered: { picked: "not_due" } })] }, { paused: true });
    expect(screen.getByText(/Nothing was due to run/)).toBeInTheDocument();
    expect(screen.queryByText(/Everyone is paused/)).not.toBeInTheDocument();
  });

  it.each<[string, RunUserResult[], string]>([
    ["people but no rows", [picker("sarah", { rows_considered: {} })], "See the People tab."],
    ["nobody", [], "The Log tab has what the run recorded."],
    [
      "only rows it skipped",
      [picker("sarah", { rows_considered: { picked: "not_due" } })],
      "Nothing was due to run. 1 row was considered and skipped.",
    ],
  ])("says where to look when a finished run has %s", (_, users, hint) => {
    show({ users });
    expect(screen.getByText(hint, { exact: false })).toBeInTheDocument();
  });
});
