import type { UseQueryResult } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";

import { DashboardStatus } from "@/components/dashboard/dashboard-status";
import type { EffectivenessReport, Run } from "@/lib/types";

type State<T> = { data?: T; failed?: boolean };

/** Only what the strip reads: loading until there is data or a failure. */
function query<T>({ data, failed = false }: State<T> = {}): UseQueryResult<T> {
  return { data, isError: failed, isPending: data === undefined && !failed } as UseQueryResult<T>;
}

function lastRunCell(report: State<EffectivenessReport>, runs: State<Run[]>) {
  render(
    <MemoryRouter>
      <DashboardStatus report={query(report)} runs={query(runs)} privacy={query()} schedule={query()} />
    </MemoryRouter>,
  );
  return within(screen.getByTestId("status-last-run"));
}

const neverRan = { runs: { last_status: null, last_finished: null } } as unknown as EffectivenessReport;
const failed = { failed: true };
const running = { id: 1, status: "running", trigger: "manual" } as Run;

describe("Dashboard: Last run, before there is a finished run to show", () => {
  it("says it doesn't know when both checks failed", () => {
    expect(lastRunCell(failed, failed).getByText("Unknown")).toBeInTheDocument();
  });

  it.each([
    ["the report failed and the runs are loading", failed, {}],
    ["the runs failed and the report is loading", {}, failed],
  ])("is still loading when %s", (_case, report, runs) => {
    const cell = lastRunCell(report, runs);
    expect(cell.getByText("Last run")).toBeInTheDocument();
    expect(cell.queryByText("None yet")).not.toBeInTheDocument();
    expect(cell.queryByText("Unknown")).not.toBeInTheDocument();
  });

  it("says none yet when the runs list is empty", () => {
    expect(lastRunCell(failed, { data: [] }).getByText("None yet")).toBeInTheDocument();
  });

  it("says none yet when the report knows of none, even with a first run still going", () => {
    expect(lastRunCell({ data: neverRan }, { data: [running] }).getByText("None yet")).toBeInTheDocument();
  });

  it("doesn't take an unfinished runs list as proof when the report failed", () => {
    expect(lastRunCell(failed, { data: [running] }).getByText("Unknown")).toBeInTheDocument();
  });
});
