import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";
import { RunProgress } from "@/components/runs/run-progress";
import type { RunDetail, RunLogEntry } from "@/lib/types";

function fixture(): RunDetail {
  return { id: 1, status: "running", began_at: "2026-09-29T00:00:00Z", finished_at: null,
    stats: { expected_users: [{ slug: "done" }, { slug: "failed" }, { slug: "skipped" }, { slug: "active" }] },
    users: [{ slug: "done", username: "Alex", status: "ok", error: null },
      { slug: "failed", username: "Sam", status: "error", error: "Plex timeout" },
      { slug: "skipped", username: "Jess", status: "skipped", error: null },
      { slug: "active", username: "Robin", status: "pending", error: null }],
  } as unknown as RunDetail;
}
// The write line as `delivery.on_write` sends it: the row's rendered name, and what the write changes.
const entries = [{ seq: 1, user: "active", stage: "delivering", counts: { row: "✨ Movies Picked for You", library: "Movies", adding: 20, removing: 9 } }] as RunLogEntry[];
function show(run: RunDetail) { render(<MemoryRouter><RunProgress run={run} entries={entries} /></MemoryRouter>); }
describe("Live run progress", () => {
  it("shows every processed person, including distinct failures and skips, without disclosure", () => {
    show(fixture());
    // Three of four people, as a percentage.
    expect(screen.getByRole("progressbar", { name: "People done" })).toHaveAttribute("aria-valuenow", "75");
    expect(screen.getByRole("link", { name: /Alex/ })).toBeVisible();
    expect(screen.getByRole("link", { name: /Sam · failed/ })).toBeVisible();
    expect(screen.getByRole("link", { name: /Jess · skipped/ })).toBeVisible();
    expect(screen.getByText("✨ Movies Picked for You")).toBeVisible();
    // The whole line opens their row, and says what the write is doing.
    const robin = screen.getByRole("link", { name: /^Robin/ });
    expect(robin).toHaveAttribute("href", "/?user=active#run-rows");
    expect(robin).toHaveTextContent("Writing to Movies");
    expect(screen.getByText("Adding 20 titles, removing 9 titles")).toBeVisible();
  });
  it("explains slow Plex writes only while someone is writing to Plex", () => {
    show(fixture());
    expect(screen.getByText("Why is this slow?")).toBeVisible();
    // The engine removes several titles at once, so the note must not say one at a time.
    expect(screen.getByText(/removing several titles from a row/)).not.toHaveTextContent(/one at a time/);
  });
  it("leaves out the slow-write explainer while nobody touches Plex", () => {
    render(<MemoryRouter><RunProgress run={fixture()} entries={[{ seq: 1, user: "active", stage: "curating", counts: { row: "Picked" } }] as RunLogEntry[]} /></MemoryRouter>);
    expect(screen.getByRole("link", { name: /^Robin/ })).toHaveTextContent("Curating with AI");
    expect(screen.queryByText("Why is this slow?")).not.toBeInTheDocument();
  });
  it("drops an unfilled placeholder from a row name that has no library to fill it", () => {
    render(<MemoryRouter><RunProgress run={fixture()} entries={[{ seq: 1, user: "active", stage: "curating", counts: { row: "✨ {library_name} Picked for You" } }] as RunLogEntry[]} /></MemoryRouter>);
    expect(screen.getByText("✨ Picked for You")).toBeVisible();
    expect(screen.queryByText(/library_name/)).not.toBeInTheDocument();
  });
  it("labels a queued run as waiting rather than in progress", () => {
    const run = fixture(); run.status = "queued"; run.began_at = null; run.users = []; show(run);
    expect(screen.getByText("Waiting to start")).toBeVisible();
    expect(screen.getByRole("heading", { name: "Queued" })).toBeVisible();
    expect(screen.queryByRole("list", { name: "In progress" })).not.toBeInTheDocument();
  });
  it("does not invent a denominator for older runs without a roster", () => {
    const run = fixture();run.stats = { users_ok: 0, users_error: 0 };show(run);
    expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
  });
  it.each(["ok", "error", "aborted"])("does not show live progress for a finished %s run", (status) => {
    const run = fixture();run.status = status as RunDetail["status"];run.finished_at = "2026-09-29T00:01:00Z";show(run);
    expect(screen.queryByRole("region", { name: "Live run progress" })).not.toBeInTheDocument();
  });
});
