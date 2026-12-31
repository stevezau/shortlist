import { screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { RunProgress } from "@/components/runs/run-progress";
import { queryKeys } from "@/lib/queries";
import type { Run, RunDetail, RunLogEntry } from "@/lib/types";
import { renderWithProviders, testClient } from "@/test/support/render-app";
import { makeEntry, makeRun, person } from "@/test/support/run-fixtures";

const ROSTER = ["sarah", "mike", "jess", "amy", "zoe"];
const at = (slug: string, status: string) => person(slug, { status });
const running = (patch: Partial<RunDetail> = {}) =>
  makeRun({
    status: "running",
    finished_at: null,
    stats: { users_ok: 0, users_error: 0, expected_users: ROSTER.map((slug) => ({ slug })) } as never,
    users: ROSTER.map((slug, i) => at(slug, i === 0 ? "ok" : "pending")),
    ...patch,
  });
const line = (user: string, stage: string) => ({ user, stage, counts: {} }) as RunLogEntry;
const show = (run: RunDetail, entries: RunLogEntry[] = [], runs: Run[] = []) => {
  const client = testClient();
  // Seeded and never stale, so no test reaches the network.
  client.setQueryDefaults(queryKeys.runs, { staleTime: Infinity });
  client.setQueryData(queryKeys.runs, runs);
  return renderWithProviders(<RunProgress run={run} entries={entries} />, { client });
};
const fact = (name: string) => screen.getByTestId(`live-${name}`);

describe("RunProgress", () => {
  afterEach(() => vi.useRealTimers());

  it("says how far it has got and how its people stand", () => {
    show(running(), ROSTER.map((slug) => line(slug, "curating")));

    expect(screen.getByRole("heading", { name: "Building rows" })).toBeInTheDocument();
    expect(fact("done")).toHaveTextContent("1 of 5 people");
    expect(fact("working")).toHaveTextContent("Working now4");
    expect(fact("waiting")).toHaveTextContent("Waiting0");
    expect(fact("added")).toHaveTextContent("New titles so far0");
    expect(screen.queryByTestId("live-failed")).not.toBeInTheDocument();
    expect(screen.getByRole("progressbar", { name: "People done" })).toHaveAttribute("aria-valuenow", "20");
    expect(screen.queryByText(/Working on/)).not.toBeInTheDocument();
  });

  it("counts the failed and the new titles once there are any", () => {
    show(
      running({
        users: [
          person("sarah", { breakdown: [makeEntry({ added: ["Heat", "Dune"] })] }),
          person("mike", { status: "error", error: "Write failed" }),
          ...ROSTER.slice(2).map((slug) => at(slug, "pending")),
        ],
      }),
      [line("sarah", "done")],
    );

    expect(fact("failed")).toHaveTextContent("Failed1");
    expect(fact("added")).toHaveTextContent("New titles so far2");
    expect(fact("waiting")).toHaveTextContent("Waiting3");
  });

  it("leaves the failed and the skipped out of Done, as the list does, and counts them on their own", () => {
    show(
      running({
        users: [
          person("sarah"),
          person("mike", { status: "error", error: "Write failed" }),
          person("jess", { status: "skipped" }),
          at("amy", "pending"),
          at("zoe", "pending"),
        ],
      }),
      [line("amy", "history")],
    );

    expect(fact("done")).toHaveTextContent("1 of 5 people");
    expect(fact("failed")).toHaveTextContent("Failed1");
    expect(fact("skipped")).toHaveTextContent("Skipped1");
    // The bar counts everyone finished, however it went.
    expect(screen.getByRole("progressbar", { name: "People done" })).toHaveAttribute("aria-valuenow", "60");
  });

  const requested = { user_ids: null, collection_ids: null, dry_run: false };
  const earlier = makeRun({
    id: 7,
    began_at: "2026-08-17T04:00:00Z",
    finished_at: "2026-08-17T04:06:00Z",
    stats: { users_ok: 5, users_error: 0, requested },
  });
  const asking = () => running({ id: 8, stats: { users_ok: 0, users_error: 0, requested } });

  it("says how long the last run of the same people and rows took", () => {
    show(asking(), [], [earlier]);

    expect(screen.getByText(/The last successful run of the same people and rows took 6m 0s\./)).toBeInTheDocument();
  });

  it("says nothing about a last run when there is none like it", () => {
    show(asking(), [], [{ ...earlier, dry_run: true }]);

    expect(screen.getByText(/so far\./)).toBeInTheDocument();
    expect(screen.queryByText(/run of the same people/)).not.toBeInTheDocument();
  });

  it.each([
    [400, "0s"],
    [52_500, "52s"],
    [108_400, "1m 48s"],
  ])("counts the time so far in whole seconds, %ims in", (ago, clock) => {
    vi.useFakeTimers({ now: new Date("2026-08-18T04:20:00Z") });
    show(running({ began_at: new Date(Date.now() - ago).toISOString() }));

    expect(screen.getByText(/so far\./).textContent).toBe(`${clock} so far.`);
  });

  it("says it is on the shared row once everyone is done", () => {
    show(
      running({
        users: ROSTER.map((slug) => at(slug, "ok")),
        stats: {
          users_ok: 5,
          users_error: 0,
          expected_users: ROSTER.map((slug) => ({ slug })),
          expected_rows: [{ slug: "popular", title: "Popular", build: "shared" }],
        } as never,
      }),
      ROSTER.map((slug) => line(slug, "done")),
    );

    expect(screen.getByText("Building the shared row")).toBeInTheDocument();
  });

  it("says it is finishing up once only server-wide work is left", () => {
    show(running(), [line("sarah", "curating"), line("Shortlist", "converged")]);

    expect(screen.getByRole("heading", { name: "Finishing up" })).toBeInTheDocument();
  });

  it("says a queued run is waiting to start", () => {
    show(running({ status: "queued", began_at: null, users: [] }));

    expect(screen.getByRole("heading", { name: "Queued" })).toBeInTheDocument();
    expect(screen.getByText("Waiting to start")).toBeInTheDocument();
  });

  it("does not invent a total for an older run without a roster", () => {
    show(running({ stats: { users_ok: 0, users_error: 0 } }));

    expect(screen.getByRole("heading", { name: "Starting" })).toBeInTheDocument();
    expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
  });

  it("is gone once the run has finished", () => {
    const { container } = show(running({ finished_at: "2026-08-18T04:24:00Z" }));

    expect(container).toBeEmptyDOMElement();
  });
});
