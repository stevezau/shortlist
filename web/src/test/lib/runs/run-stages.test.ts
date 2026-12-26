import { describe, expect, it } from "vitest";

import {
  deliveryPhase,
  describeCounts,
  describeStage,
  isTailStage,
  matchesLogFilter,
  personStatus,
  personSteps,
  writeChange,
} from "@/lib/runs/run-stages";
import type { RunLogEntry } from "@/lib/types";

describe("describeCounts", () => {
  it("says what an in-place update is about to add and remove, in which library", () => {
    expect(
      describeCounts({
        row: "Because you watched Fargo",
        library: "TV Shows",
        adding: 10,
        removing: 1,
      }),
    ).toBe("Because you watched Fargo · TV Shows · adding 10 titles · removing 1 title");
  });

  it("leaves out the side of an update that is not changing", () => {
    expect(
      describeCounts({ row: "Picked", library: "Movies", adding: 0, removing: 3 }),
    ).toBe("Picked · Movies · removing 3 titles");
  });

  it("elides a row template's placeholders", () => {
    expect(describeCounts({ row: "Because you watched {top_seed}", library: "Movies" })).toBe(
      "Because you watched … · Movies",
    );
  });

  it("leaves out a removal count of zero too", () => {
    expect(
      describeCounts({ row: "Picked", library: "Movies", adding: 4, removing: 0 }),
    ).toBe("Picked · Movies · adding 4 titles");
  });

  it("always names the library, so one row's lines in two libraries can be told apart", () => {
    // A fixed row name can contain a library's name ("Weekend Movies" in "Movies" and "4K Movies"),
    // so dropping the library when the name mentions it would leave two indistinguishable lines.
    expect(
      describeCounts({ row: "Weekend Movies", library: "Movies", creating: 30 }),
    ).toBe("Weekend Movies · Movies · new row, 30 titles");
  });

  it("reads a counted phase as progress rather than as two numbers", () => {
    expect(describeCounts({ done: 3, total: 5 })).toBe("3/5");
  });
});

describe("describeStage — a person's latest line as one status sentence", () => {
  it("spells out a row's pending write: which row, which library, what changes", () => {
    expect(
      describeStage("delivering", { row: "Picked", library: "TV Shows", adding: 10, removing: 3 }),
    ).toBe("writing the row to Plex: Picked · TV Shows · adding 10 titles · removing 3 titles");
  });

  it("calls the line before the write lock what it is — waiting, not writing", () => {
    // Emitted before the lock every person's Plex writes queue on; the write's own line follows it.
    expect(describeStage("delivering", { row: "Picked", picks: 20 })).toBe("waiting for Plex: Picked");
    expect(describeStage("delivering", { picks: 20 })).toBe("waiting for Plex");
  });

  it("names the row for other stages, with a template's placeholders elided", () => {
    expect(
      describeStage("curating", { candidates: 300, row: "Because you watched {top_seed}" }),
    ).toBe("choosing titles: Because you watched …");
  });

  it("falls back to the phase label", () => {
    expect(describeStage("history", {})).toBe("reading watch history");
    expect(describeStage("some_future_stage", {})).toBe("some_future_stage");
  });
});

describe("describeCounts", () => {
  it("uses the singular for a count of one", () => {
    expect(describeCounts({ candidates: 1, picks: 1, items: 1, wanted: 1, collections: 1, history: 1 })).toBe(
      "1 candidate · 1 pick · 1 item · 1 missing title · 1 row · 1 watched title",
    );
    expect(describeCounts({ candidates: 2 })).toBe("2 candidates");
  });

  it("says what the watched titles it searches from are, without calling them favourites", () => {
    expect(describeCounts({ history: 400, seeds: 28 })).toBe("400 watched titles · 28 used to find similar titles");
  });
});

describe("personSteps", () => {
  const line = (stage: string, ts: string, counts: Record<string, string | number> = {}) =>
    ({ seq: 0, ts, run_id: 1, user: "sarah", stage, counts }) as RunLogEntry;

  it("marks the steps before the newest line done, that line active, and the rest to do", () => {
    const steps = personSteps([
      line("queued", "2026-12-13T03:00:00Z"),
      line("history", "2026-12-13T03:00:01Z"),
      line("candidates", "2026-12-13T03:00:02Z"),
    ]);
    expect(steps.map((s) => [s.label, s.state])).toEqual([
      ["Read watch history", "done"],
      ["Find candidates", "active"],
      ["Write the row to Plex", "todo"],
    ]);
    expect(steps[0]?.ts).toBe("2026-12-13T03:00:01Z");
    expect(steps[2]?.ts).toBeUndefined();
  });

  it("shows the choosing step only once the person's log has it, with its row", () => {
    const steps = personSteps([
      line("history", "t1"),
      line("candidates", "t2"),
      line("curating", "t3", { candidates: 160, row: "Picked for {top_seed}" }),
    ]);
    const active = steps.find((s) => s.state === "active");
    expect(active?.label).toBe("Choose titles");
    expect(active?.detail).toBe("Picked for …");
  });

  it("says a row waiting on the write lock is waiting for Plex, not writing", () => {
    const steps = personSteps([line("delivering", "t1", { row: "Picked", picks: 20 })]);
    expect(steps.at(-1)).toMatchObject({ state: "active", detail: "Waiting for Plex: Picked" });
  });

  it("spells out what a write changes", () => {
    const steps = personSteps([
      line("delivering", "t1", { row: "Picked", library: "TV Shows", adding: 10, removing: 3 }),
    ]);
    expect(steps.at(-1)?.detail).toBe("Picked in TV Shows: adding 10 titles, removing 3 titles");
  });

  it("goes back to an earlier step when the person starts their next row", () => {
    const steps = personSteps([
      line("history", "t1"),
      line("candidates", "t2"),
      line("delivering", "t3", { row: "One", library: "Movies", adding: 1 }),
      line("candidates", "t4"),
    ]);
    expect(steps.map((s) => s.state)).toEqual(["done", "active", "todo"]);
  });
});

describe("personStatus", () => {
  it("names the step in sentence case, and a write by its library", () => {
    expect(personStatus("curating", { row: "Picked" })).toEqual({ text: "Choosing titles", phase: "working" });
    expect(personStatus("delivering", { row: "Picked" })).toEqual({ text: "Waiting for Plex", phase: "waiting" });
    expect(personStatus("delivering", { library: "TV Shows" })).toEqual({ text: "Writing to TV Shows", phase: "writing" });
  });
});

describe("deliveryPhase and writeChange", () => {
  it("tells the wait for the write lock from the write itself", () => {
    expect(deliveryPhase("delivering", { row: "Picked", picks: 20 })).toBe("waiting");
    expect(deliveryPhase("delivering", { row: "Picked", library: "Movies" })).toBe("writing");
    expect(deliveryPhase("curating", { row: "Picked" })).toBeNull();
  });

  it("describes a write's change without its row or library", () => {
    expect(writeChange({ row: "Picked", library: "Movies", adding: 2, removing: 1 })).toBe(
      "adding 2 titles, removing 1 title",
    );
  });
});

describe("server-wide stage names", () => {
  it("words a library served from cache instead of printing the stage name", () => {
    expect(describeStage("indexed (cached)")).toBe("library read");
  });

  it("counts the stranded-row result as part of the run's tail", () => {
    expect(isTailStage("converged")).toBe(true);
  });
});

describe("matchesLogFilter", () => {
  const people = new Set(["sarah"]);

  it("keeps only the run's own people under Per-person", () => {
    expect(matchesLogFilter("people", "history", "sarah", people)).toBe(true);
    // A library title and a shared row are subjects too, and neither is a person.
    expect(matchesLogFilter("people", "indexing", "Movies", people)).toBe(false);
    expect(matchesLogFilter("people", "delivering", "shared_popular", people)).toBe(false);
    expect(matchesLogFilter("people", "warning", "", people)).toBe(false);
  });
});
