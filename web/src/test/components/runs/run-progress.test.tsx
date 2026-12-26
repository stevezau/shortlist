import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { RunProgress } from "@/components/runs/run-progress";
import type { RunDetail, RunLogEntry } from "@/lib/types";
import { makeRun, makeRunUser } from "@/test/support/run-fixtures";

const ROSTER = ["sarah", "mike", "jess", "amy", "zoe"];
const person = (slug: string, status: string) => makeRunUser({ slug, username: slug, display_name: slug, status });
const running = (patch: Partial<RunDetail> = {}) =>
  makeRun({
    status: "running",
    finished_at: null,
    stats: { users_ok: 0, users_error: 0, expected_users: ROSTER.map((slug) => ({ slug })) } as never,
    users: ROSTER.map((slug, i) => person(slug, i === 0 ? "ok" : "pending")),
    ...patch,
  });
const line = (user: string, stage: string) => ({ user, stage, counts: {} }) as RunLogEntry;
const show = (run: RunDetail, entries: RunLogEntry[] = []) => render(<RunProgress run={run} entries={entries} />);

describe("RunProgress", () => {
  it("says how far it has got and names who it is on, counting the rest", () => {
    show(running(), ROSTER.map((slug) => line(slug, "curating")));

    expect(screen.getByRole("heading", { name: "Building rows" })).toBeInTheDocument();
    expect(screen.getByText("1 of 5 people")).toBeInTheDocument();
    expect(screen.getByRole("progressbar", { name: "People done" })).toHaveAttribute("aria-valuenow", "20");
    expect(screen.getByText("Working on amy, jess, mike and 1 more person")).toBeInTheDocument();
  });

  it("says it is on the shared row once everyone is done", () => {
    show(
      running({
        users: ROSTER.map((slug) => person(slug, "ok")),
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
