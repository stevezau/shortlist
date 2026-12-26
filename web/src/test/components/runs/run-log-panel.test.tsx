import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { RunLogPanel } from "@/components/runs/run-log-panel";
import type { RunLogEntry } from "@/lib/types";

function entry(patch: Partial<RunLogEntry>): RunLogEntry {
  return {
    seq: 0,
    ts: "2026-09-23T02:00:00Z",
    run_id: 5,
    user: "sarah",
    stage: "history",
    counts: {},
    level: "info",
    ...patch,
  };
}

/**
 * A line the run's own work logged at WARNING or ERROR (`runs.log.capture_warnings`): no person, the
 * level as its stage, the message as its reason. Before these existed the log carried narration only,
 * and a run's real warnings reached nobody but the container's log.
 */
const entries: RunLogEntry[] = [
  entry({ seq: 0 }),
  entry({
    seq: 1,
    user: "",
    stage: "warning",
    level: "warning",
    reason: "Plex returned 1 watched title with no tmdb:// guid",
  }),
  entry({
    seq: 2,
    user: "",
    stage: "error",
    level: "error",
    reason: "plex.tv refused a filter write",
  }),
];

function renderPanel() {
  render(
    <RunLogPanel runId={5} entries={entries} running={false} people={["sarah"]} />,
  );
  return within(screen.getByRole("log", { name: /Run activity log/i }));
}

describe("RunLogPanel — lines the run logged at a level", () => {
  it("shows a warning in the warning colour, with no person in its subject column", () => {
    const log = renderPanel();

    const message = log.getByText(/no tmdb:\/\/ guid/);
    expect(message).toHaveClass("text-warning");
    expect(message).toHaveTextContent(/^warning: Plex returned/);
    // A blank subject rendered as an empty bold column; it has no person, like a server-wide phase.
    expect(message.previousElementSibling?.textContent).toBe("");
  });

  it("shows an error-level line as an error", () => {
    const log = renderPanel();

    expect(log.getByText(/refused a filter write/)).toHaveClass(
      "text-destructive-text",
    );
  });

  it("keeps an error-level line under Errors and both out of Per-person", async () => {
    const user = userEvent.setup();
    const log = renderPanel();

    await user.click(screen.getByRole("button", { name: "Errors" }));
    expect(log.getByText(/refused a filter write/)).toBeInTheDocument();
    expect(log.queryByText(/no tmdb:\/\/ guid/)).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Per-person" }));
    expect(log.queryByText(/no tmdb:\/\/ guid/)).not.toBeInTheDocument();
    expect(log.queryByText(/refused a filter write/)).not.toBeInTheDocument();
    expect(log.getByText("sarah")).toBeInTheDocument();
  });
});

describe("RunLogPanel — Per-person", () => {
  it("leaves out library and shared-row lines", async () => {
    render(
      <RunLogPanel
        runId={5}
        entries={[
          entry({ seq: 0 }),
          entry({ seq: 1, user: "Movies", stage: "indexing" }),
          entry({ seq: 2, user: "shared_popular", stage: "delivering" }),
        ]}
        running={false}
        people={["sarah"]}
      />,
    );
    const log = within(screen.getByRole("log", { name: /Run activity log/i }));
    expect(log.getByText("Movies")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Per-person" }));

    expect(log.getByText("sarah")).toBeInTheDocument();
    expect(log.queryByText("Movies")).not.toBeInTheDocument();
    expect(log.queryByText("shared_popular")).not.toBeInTheDocument();
  });
});

describe("RunLogPanel — Follow", () => {
  it("scrolls to the newest line instantly, never smoothly", () => {
    // A smooth scroll fired scroll events part-way down, which read as the reader scrolling up and
    // turned Follow off the moment the tab opened. jsdom fires no scroll events, so this pins the
    // scroll's behaviour; the browser check is in the pull request.
    const calls: ScrollToOptions[] = [];
    const original = HTMLElement.prototype.scrollTo;
    HTMLElement.prototype.scrollTo = function (options?: ScrollToOptions | number) {
      if (typeof options === "object") calls.push(options);
    } as typeof HTMLElement.prototype.scrollTo;
    try {
      render(<RunLogPanel runId={5} entries={entries} running people={["sarah"]} />);
    } finally {
      HTMLElement.prototype.scrollTo = original;
    }
    expect(calls.length).toBeGreaterThan(0);
    expect(calls.every((call) => call.behavior === "auto")).toBe(true);
    expect(screen.getByRole("switch", { name: "Follow new log lines" })).toBeChecked();
  });

  it("offers a way back to the newest line once Follow is off", async () => {
    render(<RunLogPanel runId={5} entries={entries} running people={["sarah"]} />);
    const follow = screen.getByRole("switch", { name: "Follow new log lines" });
    expect(screen.queryByRole("button", { name: "Jump to latest" })).not.toBeInTheDocument();

    await userEvent.click(follow);
    await userEvent.click(screen.getByRole("button", { name: "Jump to latest" }));

    expect(follow).toBeChecked();
    expect(screen.queryByRole("button", { name: "Jump to latest" })).not.toBeInTheDocument();
  });

  it("turns Follow off when the reader scrolls up, and not while they stay at the bottom", () => {
    render(<RunLogPanel runId={5} entries={entries} running people={["sarah"]} />);
    const follow = screen.getByRole("switch", { name: "Follow new log lines" });
    const log = screen.getByRole("log", { name: /Run activity log/i });
    // jsdom has no layout, so the box's geometry is supplied.
    Object.defineProperty(log, "scrollHeight", { configurable: true, value: 1000 });
    Object.defineProperty(log, "clientHeight", { configurable: true, value: 300 });
    Object.defineProperty(log, "scrollTop", { configurable: true, writable: true, value: 700 });
    fireEvent.scroll(log);
    expect(follow).toBeChecked();

    log.scrollTop = 200;
    fireEvent.scroll(log);
    expect(follow).not.toBeChecked();
  });
});

describe("RunLogPanel — download", () => {
  it("links to this run's log as a text file", () => {
    renderPanel();

    const link = screen.getByRole("link", { name: "Download" });
    expect(link).toHaveAttribute("href", "/api/runs/5/log?format=text");
    expect(link).toHaveAttribute("download");
  });
});

describe("RunLogPanel — who a line is about", () => {
  const lines = [
    entry({ seq: 0, user: "sarah_p" }),
    entry({ seq: 1, user: "mike" }),
    entry({ seq: 2, user: "popular-tonight" }),
  ];
  const names = new Map([
    ["sarah_p", "Sarah Park"],
    ["mike", "Zed Mike"],
  ]);

  function renderNamed() {
    render(
      <RunLogPanel
        runId={5}
        entries={lines}
        running={false}
        people={["mike", "popular-tonight", "sarah_p"]}
        names={names}
      />,
    );
    return within(screen.getByRole("log", { name: /Run activity log/i }));
  }

  it("shows names in the subject column and the person filter, keeping unknown subjects as sent", () => {
    const log = renderNamed();

    expect(log.getByText("Sarah Park")).toBeInTheDocument();
    expect(log.getByText("popular-tonight")).toBeInTheDocument();
    expect(log.queryByText("sarah_p")).not.toBeInTheDocument();
    const filter = screen.getByRole("combobox", { name: "Filter by person" });
    expect(within(filter).getAllByRole("option").map((o) => o.textContent)).toEqual([
      "Everyone",
      "popular-tonight",
      "Sarah Park",
      "Zed Mike",
    ]);
  });

  it("finds a person's lines by their name, and filters by them", async () => {
    const log = renderNamed();

    await userEvent.type(screen.getByRole("textbox", { name: "Search the activity log" }), "park");
    expect(log.getByText("Sarah Park")).toBeInTheDocument();
    expect(log.queryByText("Zed Mike")).not.toBeInTheDocument();

    await userEvent.clear(screen.getByRole("textbox", { name: "Search the activity log" }));
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Filter by person" }), "mike");
    expect(log.getByText("Zed Mike")).toBeInTheDocument();
    expect(log.queryByText("Sarah Park")).not.toBeInTheDocument();
  });
});
