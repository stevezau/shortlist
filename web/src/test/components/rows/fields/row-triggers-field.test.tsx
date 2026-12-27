import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { RowTriggersField } from "@/components/rows/fields/row-triggers-field";
import type * as ApiModule from "@/lib/api";
import { blankInput } from "@/lib/rows/collections";
import { refreshLine, sharedGapPatch, triggersForMedia } from "@/lib/rows/triggers";
import type { CollectionInput, RowRefresh, RowTrigger } from "@/lib/types";
import { timeOfDay } from "@/lib/when";

const { getLibraries, getRowRefreshes } = vi.hoisted(() => ({ getLibraries: vi.fn(), getRowRefreshes: vi.fn() }));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return { ...actual, api: { getLibraries, getRowRefreshes } };
});

const HEAT: RowRefresh = {
  id: 1,
  user_id: 2,
  person: "sarah",
  event: "finished_film",
  title: "Heat",
  year: 1995,
  status: "done",
  reason: "",
  added: 3,
  removed: 3,
  changed: 3,
  at: new Date().toISOString(),
  due_at: null,
  run_id: 12,
};

function Harness({ patch, seedNamed }: { patch: Partial<CollectionInput>; seedNamed?: boolean }) {
  const [input, setInput] = useState<CollectionInput>({ ...blankInput(), ...patch });
  return (
    <>
      <RowTriggersField
        input={input}
        set={(next) => setInput((prev) => ({ ...prev, ...next }))}
        rowId={7}
        seedNamed={seedNamed}
      />
      <output>{JSON.stringify([input.triggers, input.trigger_gap_minutes])}</output>
    </>
  );
}

function renderField(patch: Partial<CollectionInput> = {}, seedNamed = false) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <Harness patch={patch} seedNamed={seedNamed} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { saved: () => JSON.parse(screen.getByRole("status").textContent ?? "") as unknown };
}

/** A trigger as the editor writes it, with no filter. */
const trigger = (event: RowTrigger["event"], patch: Partial<RowTrigger> = {}): RowTrigger => ({
  event,
  genres: [],
  genre_rule: "only",
  libraries: [],
  any_library: false,
  in_row: false,
  ...patch,
});

const ON: Partial<CollectionInput> = { triggers: [trigger("finished_film")] };

const LIBRARIES = [
  { key: "1", title: "Films", type: "movie" },
  { key: "2", title: "Kids films", type: "movie" },
  { key: "3", title: "Series", type: "show" },
];

describe("Refresh when someone watches", () => {
  beforeEach(() => {
    getLibraries.mockResolvedValue([]);
    getRowRefreshes.mockResolvedValue({ refreshes: [] });
  });

  it("turns on for films and whole shows, and off to no trigger", async () => {
    const { saved } = renderField();
    const toggle = screen.getByRole("switch", { name: "Refresh when someone watches" });

    await userEvent.click(toggle);
    expect(saved()).toEqual([
      [
        trigger("finished_film"),
        trigger("finished_show"),
      ],
      null,
    ]);
    await userEvent.click(toggle);

    expect(saved()).toEqual([[], null]);
  });

  it("puts a picked genre on every event", async () => {
    const { saved } = renderField(ON);

    await userEvent.click(screen.getByRole("button", { name: "An episode" }));
    await userEvent.click(screen.getByRole("button", { name: "Only these" }));
    await userEvent.click(screen.getByRole("button", { name: "Crime" }));

    expect(saved()).toEqual([
      [
        trigger("finished_film", { genres: ["Crime"] }),
        trigger("finished_episode", { genres: ["Crime"] }),
      ],
      null,
    ]);
  });

  it("offers a row of one person's gaps from 10 minutes", () => {
    renderField(ON);

    expect(screen.getByRole("button", { name: "10 minutes" })).toHaveAttribute("aria-pressed", "true");
  });

  it("offers a shared row nothing under an hour", () => {
    renderField({ ...ON, build: "shared" });

    expect(screen.queryByRole("button", { name: "10 minutes" })).toBeNull();
    expect(screen.getByRole("button", { name: "1 hour" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "A day" })).toBeInTheDocument();
  });

  it("raises a short gap only when the row is shared", () => {
    expect(sharedGapPatch({ build: "shared", trigger_gap_minutes: 10 })).toEqual({ trigger_gap_minutes: 60 });
    expect(sharedGapPatch({ build: "shared", trigger_gap_minutes: null })).toEqual({});
    expect(sharedGapPatch({ build: "per_person", trigger_gap_minutes: 10 })).toEqual({});
  });

  it("lists the last refreshes in a line each", async () => {
    getRowRefreshes.mockResolvedValue({ refreshes: [HEAT] });
    renderField(ON);

    expect(await screen.findByText(/Heat, 3 titles changed, for sarah/)).toBeInTheDocument();
    expect(refreshLine({ ...HEAT, status: "unchanged", person: null })).toMatch(/Heat, no change$/);
  });

  it("says when a waiting refresh is due", async () => {
    const due = new Date();
    due.setHours(22, 50, 0, 0);
    getRowRefreshes.mockResolvedValue({
      refreshes: [{ ...HEAT, status: "waiting", due_at: due.toISOString(), run_id: null }],
    });
    renderField(ON);

    expect(await screen.findByText(`Due ${timeOfDay(due.toISOString())}`)).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "See the run" })).not.toBeInTheDocument();
  });

  it("links a finished refresh to its run", async () => {
    getRowRefreshes.mockResolvedValue({ refreshes: [HEAT] });
    renderField(ON);

    expect(await screen.findByRole("link", { name: "See the run" })).toHaveAttribute("href", "/runs/12");
  });

  it.each([
    ["movie", ["A film"]],
    ["show", ["An episode", "A season", "A whole show"]],
    ["both", ["A film", "An episode", "A season", "A whole show"]],
  ] as const)("offers a %s row only the events it can fire", (media, labels) => {
    renderField({ ...ON, media });

    const events = within(screen.getByRole("group", { name: "When they finish" }));
    expect(events.getAllByRole("button").map((button) => button.textContent)).toEqual(labels);
  });

  it("turns a film row on for films alone", async () => {
    const { saved } = renderField({ media: "movie" });

    await userEvent.click(screen.getByRole("switch", { name: "Refresh when someone watches" }));

    expect(saved()).toEqual([[trigger("finished_film")], null]);
  });

  it("drops the events a row's new media can't fire", () => {
    const both = [trigger("finished_film"), trigger("finished_season"), trigger("finished_show")];

    expect(triggersForMedia(both, "movie")).toEqual([trigger("finished_film")]);
    expect(triggersForMedia(both, "show")).toEqual([trigger("finished_season"), trigger("finished_show")]);
    expect(triggersForMedia(both, "both")).toEqual(both);
  });

  it("saves genres to leave out, and says when none is picked", async () => {
    const { saved } = renderField(ON);

    await userEvent.click(screen.getByRole("button", { name: "All except these" }));
    expect(screen.getByText("Pick at least one.")).toBeInTheDocument();
    expect(saved()).toEqual([[trigger("finished_film")], null]);

    await userEvent.click(screen.getByRole("button", { name: "Horror" }));
    expect(saved()).toEqual([[trigger("finished_film", { genres: ["Horror"], genre_rule: "except" })], null]);
    expect(screen.queryByText("Pick at least one.")).toBeNull();

    await userEvent.click(screen.getByRole("button", { name: "Any genre" }));
    expect(saved()).toEqual([[trigger("finished_film")], null]);
    expect(screen.queryByRole("button", { name: "Horror" })).toBeNull();
  });

  it("reopens a saved rule as it was", () => {
    renderField({ triggers: [trigger("finished_film", { genres: ["Horror"], genre_rule: "except" })] });

    expect(screen.getByRole("button", { name: "All except these" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "Horror" })).toHaveAttribute("aria-pressed", "true");
  });

  it("chooses among the libraries the row builds in", async () => {
    getLibraries.mockResolvedValue(LIBRARIES);
    const { saved } = renderField({ ...ON, media: "movie", library_keys: ["2"] });
    expect(screen.getByRole("button", { name: "This row’s libraries" })).toHaveAttribute("aria-pressed", "true");

    await userEvent.click(screen.getByRole("button", { name: "Choose" }));
    expect(screen.getByText("Pick at least one.")).toBeInTheDocument();
    await userEvent.click(await screen.findByRole("button", { name: "Kids films" }));

    expect(screen.queryByRole("button", { name: "Films" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Series" })).toBeNull();
    expect(saved()).toEqual([[trigger("finished_film", { libraries: ["2"] })], null]);
  });

  it("can count any library", async () => {
    const { saved } = renderField({ triggers: [trigger("finished_film", { libraries: ["1"] })] });

    await userEvent.click(screen.getByRole("button", { name: "Any library" }));

    expect(saved()).toEqual([[trigger("finished_film", { any_library: true })], null]);
  });

  it("can ask that the title was in this row", async () => {
    const { saved } = renderField(ON);

    await userEvent.click(screen.getByRole("switch", { name: "Only if it was in this row" }));

    expect(saved()).toEqual([[trigger("finished_film", { in_row: true })], null]);
  });

  it.each([
    ["a row holding both kinds", {}, false, 1],
    ["a film row", { media: "movie" }, false, 0],
    ["an AI agent row", { theme_mode: "agent" }, false, 0],
    ["a just finished row", { candidate_sources: ["just_finished"] }, false, 0],
    ["a row named after a watch", {}, true, 0],
  ] as const)("says one side updates at a time on %s", (_name, patch, seedNamed, lines) => {
    renderField({ ...ON, ...patch } as Partial<CollectionInput>, seedNamed);

    expect(screen.queryAllByText(/A film updates only the film side/)).toHaveLength(lines);
  });
});
