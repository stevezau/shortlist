/** The run summary says how much of what a run delivered the AI web search found (#152). */
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { RunStatTiles } from "@/components/runs/run-stat-tiles";
import { makeTilesRun } from "@/test/run-fixtures";

function renderShare(web_share: unknown) {
  render(<RunStatTiles run={makeTilesRun({ web_share })} />);
}

describe("the AI-search share line", () => {
  it("shows the share of all rows and of the Picked for You row", () => {
    renderShare({ picked: 0.06, all: 0.27 });
    const line = screen.getByText("Titles from AI web search").closest("p");
    expect(line).toHaveTextContent("Titles from AI web search 27% (Picked for You: 6%)");
  });

  it("leaves the Picked for You figure out when the run delivered none", () => {
    renderShare({ picked: null, all: 0.5 });
    const line = screen.getByText("Titles from AI web search").closest("p");
    expect(line).toHaveTextContent("50%");
    expect(line).not.toHaveTextContent("Picked for You");
  });

  it("leaves the Picked for You figure out when it equals the overall one", () => {
    renderShare({ picked: 0.19, all: 0.19 });
    const line = screen.getByText("Titles from AI web search").closest("p");
    expect(line).toHaveTextContent("19%");
    expect(line).not.toHaveTextContent("Picked for You");
  });

  it("is hidden when the run did not use the AI web search", () => {
    renderShare(null);
    expect(screen.queryByText("Titles from AI web search")).not.toBeInTheDocument();
  });

  it("is hidden when the run delivered no picks", () => {
    renderShare({ picked: null, all: null });
    expect(screen.queryByText("Titles from AI web search")).not.toBeInTheDocument();
  });

  it("is hidden on a run recorded before the figure existed", () => {
    render(<RunStatTiles run={makeTilesRun()} />);
    expect(screen.queryByText("Titles from AI web search")).not.toBeInTheDocument();
  });
});
