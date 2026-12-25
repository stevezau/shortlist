import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { NeedsALook, WHY_GAVE_UP } from "@/components/dashboard/engagement";
import type { EffectivenessReport } from "@/lib/types";

import reportService from "../../../shortlist/server/services/report_service.py?raw";

function panelGone() {
  expect(screen.queryByText("Worth a look")).toBeNull();
}

function report(over: Partial<EffectivenessReport> = {}): EffectivenessReport {
  return {
    // `users_idle` deliberately NOT equal to `users_with_picks - users_watched`. It was 10/4/6,
    // where the subtraction gives the same 6 — so the card could derive the number instead of
    // reading it and nothing failed, which is the exact regression the comment in `engagement.tsx`
    // says that field exists to prevent (the two populations are differently scoped). 10 - 4 = 6,
    // but the API says 7, and the API is right.
    coverage: { users_with_picks: 10, users_watched: 4, users_idle: 7 },
    per_row: [],
    requests: { sent: 0, pending: 0, watched_after_sent: 0 },
    // A MATURED cohort. The card holds back its "nothing landed" warnings while `landing.rate` is
    // null — too early to judge, which it then says itself — so without a rate here these tests would
    // assert warnings the product deliberately withholds on a new install. `rate: 0` is a real
    // measurement of zero; `null` is "we cannot say".
    overall: { dropped: 0, bounced: 0, landing: { rate: 0, matured_days: 30 } },
    ...over,
  } as unknown as EffectivenessReport;
}

function renderPanel(r = report()) {
  render(<NeedsALook report={r} />);
}

describe("NeedsALook", () => {
  it("leads with the people who got picks and watched nothing", async () => {
    // The biggest silent failure on a server: rows delivered, nobody looked. Nothing else on the
    // dashboard says it — every other figure counts what people DID.
    renderPanel();

    expect(
      await screen.findByText(/people who got picks watched none/),
    ).toBeInTheDocument();
    // 7, the API's own figure — NOT `users_with_picks - users_watched`, which is 6 here. The two used
    // to be equal in this fixture, which is what let the card derive it instead of reading it.
    expect(screen.getByText("7")).toBeInTheDocument();
  });

  it("says so plainly when more than half the server ignored their row", async () => {
    // "6 of 10" and "9 of 10" are different problems: the second is not a picking problem at all.
    renderPanel(
      report({
        coverage: { users_with_picks: 10, users_watched: 1, users_idle: 9 },
      } as never),
    );

    // Behind the (i) now — present and reachable, not printed under the finding. The idle item is
    // the first problem in the list, so its control is the first one.
    const why = await screen.findAllByRole("button", { name: /why/i });
    await userEvent.click(why[0]!);
    expect(await screen.findByText(/More than half/)).toBeInTheDocument();
  });

  it("names a row that delivered and landed nothing", async () => {
    renderPanel(
      report({
        per_row: [
          {
            slug: "dud",
            library: "Movies",
            name: "Dud Row",
            delivered: 400,
            watched: 0,
            finished: 0,
            deleted: false,
          },
          {
            slug: "ok",
            library: "Movies",
            name: "Fine Row",
            delivered: 400,
            watched: 9,
            finished: 9,
            deleted: false,
          },
        ],
      } as never),
    );

    expect(await screen.findByText("Dud Row")).toBeInTheDocument();
    expect(screen.queryByText("Fine Row")).not.toBeInTheDocument();
  });

  it("ignores a row too small to conclude anything from", async () => {
    // Three picks and no watches is a quiet week, not a broken row.
    renderPanel(
      report({
        per_row: [
          {
            slug: "tiny",
            library: "Movies",
            name: "Tiny Row",
            delivered: 3,
            watched: 0,
            finished: 0,
            deleted: false,
          },
        ],
      } as never),
    );

    await screen.findByText(/people who got picks watched none/);
    expect(screen.queryByText("Tiny Row")).not.toBeInTheDocument();
  });

  it("merges a row that appears in two libraries into one line with the picks summed", async () => {
    const row = (library: string, delivered: number) => ({
      slug: "docs",
      library,
      name: "Documentaries for You",
      delivered,
      watched: 0,
      finished: 0,
      deleted: false,
    });
    renderPanel(
      report({
        coverage: { users_with_picks: 10, users_watched: 8, users_idle: 2 },
        per_row: [row("Movies", 15), row("TV", 12)],
      } as never),
    );

    const lines = await screen.findAllByText("Documentaries for You");
    expect(lines).toHaveLength(1);
    expect(lines[0]!.closest("li")!.textContent).toMatch(/delivered 27 picks and none were watched/);
  });

  it("does not call a merged row dead when it landed a watch in either library", async () => {
    const row = (library: string, watched: number) => ({
      slug: "docs",
      library,
      name: "Documentaries for You",
      delivered: 40,
      watched,
      finished: 0,
      deleted: false,
    });
    renderPanel(
      report({
        coverage: { users_with_picks: 10, users_watched: 8, users_idle: 2 },
        per_row: [row("Movies", 0), row("TV", 3)],
      } as never),
    );

    await screen.findByText(/people who got picks watched none/);
    expect(screen.queryByText("Documentaries for You")).toBeNull();
  });

  it("takes no space at all rather than rendering an empty list", async () => {
    renderPanel(
      report({
        coverage: { users_with_picks: 4, users_watched: 4, users_idle: 0 },
      } as never),
    );

    panelGone();
    expect(document.querySelectorAll("li").length).toBe(0);
  });

  it("flags requested titles that nobody watched", async () => {
    renderPanel(
      report({
        requests: { sent: 34, pending: 53, watched_after_sent: 0 },
      } as never),
    );

    expect(
      await screen.findByText(/requested titles haven.t been watched/),
    ).toBeInTheDocument();
    expect(screen.getByText("34")).toBeInTheDocument();
  });

  it("stays quiet about requests once one has been watched", async () => {
    renderPanel(
      report({
        requests: { sent: 34, pending: 0, watched_after_sent: 1 },
      } as never),
    );

    await screen.findByText(/people who got picks watched none/);
    expect(screen.queryByText(/requested titles/)).toBeNull();
  });

  it("ignores a handful of requests, which prove nothing either way", async () => {
    renderPanel(
      report({
        requests: { sent: 2, pending: 0, watched_after_sent: 0 },
      } as never),
    );

    await screen.findByText(/people who got picks watched none/);
    expect(screen.queryByText(/requested titles/)).toBeNull();
  });
});

describe("NeedsALook — the thresholds it acts on", () => {
  /** Coverage with the fields this card reads overridden; the rest kept whole. */
  const coverage = (over: Record<string, number>) =>
    ({
      users_enabled: 10,
      users_total: 10,
      users_with_picks: 10,
      users_watched: 4,
      users_idle: 7,
      users_watched_delta: 0,
      rows_enabled: 1,
      ...over,
    }) as unknown as EffectivenessReport["coverage"];

  const row = (over: Record<string, unknown> = {}) => ({
    slug: "r",
    section_key: "1",
    library: "Movies",
    name: "Dud Row",
    deleted: false,
    delivered: 100,
    watched: 0,
    finished: 0,
    ...over,
  });

  it("flags a row at exactly the delivery floor, and not one below it", async () => {
    // The gate is `delivered >= 20`. It survived being moved anywhere between 4 and 400 because the
    // fixtures only ever used 3 and 400 — so nothing pinned where the line actually is.
    renderPanel(report({ per_row: [row({ delivered: 20 })] }));
    expect(await screen.findByText(/delivered 20 picks/)).toBeTruthy();

    cleanup();
    renderPanel(report({ coverage: coverage({ users_idle: 0 }), per_row: [row({ delivered: 19 })] }));
    panelGone();
    expect(screen.queryByText(/delivered 19 picks/)).toBeNull();
  });

  it("only says 'none were watched' when none were", async () => {
    // `watched === 0` survived being loosened to `<= 8`, which puts a FALSE STATEMENT on screen: a
    // row that landed 8 picks announced as having landed none.
    renderPanel(report({ coverage: coverage({ users_idle: 0 }), per_row: [row({ watched: 1 })] }));

    panelGone();
    expect(screen.queryByText(/none were watched/)).toBeNull();
  });

  it("does not nag about a row the owner already deleted", async () => {
    renderPanel(report({ coverage: coverage({ users_idle: 0 }), per_row: [row({ deleted: true })] }));

    panelGone();
    expect(screen.queryByText(/Dud Row/)).toBeNull();
  });

  it("lists up to three dead rows, not one", async () => {
    const rows = [1, 2, 3, 4].map((n) => row({ slug: `r${n}`, name: `Dud ${n}` }));
    renderPanel(report({ per_row: rows }));

    expect(await screen.findByText(/Dud 1/)).toBeTruthy();
    expect(screen.getByText(/Dud 2/)).toBeTruthy();
    expect(screen.getByText(/Dud 3/)).toBeTruthy();
    expect(screen.queryByText(/Dud 4/)).toBeNull(); // bounded at three
  });

  it("keeps the 'more than half' hint for more than half, and withholds it otherwise", async () => {
    // Forcing the hint on survived: every fixture reaching this line already had idle >= half, so
    // nothing ever asserted its ABSENCE.
    renderPanel(report({ coverage: coverage({ users_watched: 8, users_idle: 2 }) }));

    expect(await screen.findByText(/people who got picks watched none/)).toBeTruthy();
    // No (i) at all when there is no hint to give — the control must not appear for its own sake.
    expect(screen.queryByRole("button", { name: /why/i })).toBeNull();
  });

  it("says 'More than half' from six of ten, not at exactly five", async () => {
    renderPanel(report({ coverage: coverage({ users_idle: 5 }) }));
    expect(await screen.findByText(/people who got picks watched none/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /why/i })).toBeNull();

    cleanup();
    renderPanel(report({ coverage: coverage({ users_idle: 6 }) }));
    await userEvent.click(await screen.findByRole("button", { name: /why/i }));
    expect(await screen.findByText(/More than half/)).toBeInTheDocument();
  });

  it("drops the per-row lines when everyone with picks is idle", async () => {
    renderPanel(report({ coverage: coverage({ users_idle: 10 }), per_row: [row()] }));

    expect(await screen.findByText(/people who got picks watched none/)).toBeTruthy();
    expect(screen.queryByText(/Dud Row/)).toBeNull();
  });

  it("says how many more dead rows there are than it lists", async () => {
    const rows = [1, 2, 3, 4, 5].map((n) => row({ slug: `r${n}`, name: `Dud ${n}` }));
    renderPanel(report({ coverage: coverage({ users_idle: 0 }), per_row: rows }));

    expect(await screen.findByText(/2 more rows/)).toBeInTheDocument();
    cleanup();
    renderPanel(report({ coverage: coverage({ users_idle: 0 }), per_row: rows.slice(0, 4) }));
    expect(await screen.findByText(/1 more row /)).toBeInTheDocument();
  });

  it("counts a watch after the same number of hours as the server", () => {
    const server = /^SETTLING_HOURS = (\d+)$/m.exec(reportService)?.[1];
    expect(WHY_GAVE_UP).toContain(`counted after ${server}h`);
  });

  it("reports a single idle person rather than rounding them away", async () => {
    renderPanel(report({ coverage: coverage({ users_watched: 9, users_idle: 1 }) }));

    expect(await screen.findByText(/people who got picks watched none/)).toBeTruthy();
  });

  it("needs five sent requests before calling them unwatched", async () => {
    const requests = { sent: 5, pending: 0, watched_after_sent: 0 };
    renderPanel(report({ requests }));
    expect(await screen.findByText(/requested titles/)).toBeTruthy();

    cleanup();
    renderPanel(report({ coverage: coverage({ users_idle: 0 }), requests: { ...requests, sent: 4 } }));
    panelGone();
    expect(screen.queryByText(/requested titles/)).toBeNull();
  });
});

describe("NeedsALook before picks have matured", () => {
  it("says it is too early rather than that everyone watched something", async () => {
    // `landing.rate === null` holds back the idle-people and empty-row warnings until a pick has had its
    // full window. Without saying so the card would report an all-clear it had not checked.
    renderPanel(
      report({
        coverage: { users_with_picks: 4, users_watched: 0, users_idle: 4 },
        overall: { dropped: 0, bounced: 0, landing: { rate: null, matured_days: 30 } },
      } as never),
    );

    expect(await screen.findByText(/too early to say who isn.t watching/i)).toBeInTheDocument();
    expect(screen.getByText(/30 days/)).toBeInTheDocument();
  });

  it("does not treat a report with no landing block as too early", () => {
    // Absent is no opinion; only the server's `null` holds the warnings back.
    renderPanel(
      report({
        coverage: { users_with_picks: 4, users_watched: 4, users_idle: 0 },
        overall: {},
      } as never),
    );

    panelGone();
  });
});
