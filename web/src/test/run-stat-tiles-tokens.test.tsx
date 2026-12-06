/**
 * The AI TOKENS tile has to keep saying where the tokens went.
 *
 * Splitting the total into input and output (06178b83) replaced the hint outright, so a run that
 * recorded both the split and the per-step breakdown showed only "N in · M out". The split and the
 * steps now sit in the tooltip together, so neither is dropped.
 */
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { RunStatTiles } from "@/components/runs/run-stat-tiles";
import { makeTilesRun } from "@/test/run-fixtures";

function renderTokenTile(stats: Record<string, unknown>): { tile: HTMLElement; title: string } {
  render(<RunStatTiles run={makeTilesRun({}, stats)} />);
  const tile = screen.getByText("AI tokens").closest<HTMLElement>("[title]");
  if (!tile) throw new Error("the AI tokens tile did not render");
  return { tile, title: tile.getAttribute("title") ?? "" };
}

describe("the AI TOKENS tile", () => {
  it("shows only the total on the line and keeps input, output and steps in the tooltip", () => {
    const { tile, title } = renderTokenTile({
      llm_tokens: 520088,
      llm_output_tokens: 20088,
      llm_tokens_by_step: { curate: 52625, llm_web: 467463 },
    });

    expect(tile).toHaveTextContent("AI tokens 520,088");
    expect(tile).not.toHaveTextContent(" in");
    // Every other fact on the strip has an icon; this one must too.
    expect(tile.querySelector("svg")).not.toBeNull();
    expect(title).toContain("500,000 in, 20,088 out");
    expect(title).toContain("web search 467,463, final picks 52,625");
  });

  it("does not repeat the total as a one-step breakdown", () => {
    const { title } = renderTokenTile({
      llm_tokens: 360939,
      llm_output_tokens: 90782,
      llm_tokens_by_step: { llm_web: 360939 },
    });

    expect(title).toContain("270,157 in, 90,782 out");
    expect(title).not.toContain("web search");
  });

  it("shows only input and output when the run recorded the split but no steps", () => {
    const { title } = renderTokenTile({ llm_tokens: 520088, llm_output_tokens: 20088 });

    expect(title).toContain("500,000 in, 20,088 out");
    expect(title).not.toMatch(/web search|final picks/);
  });

  it("keeps the steps without a split for a run recorded before the split", () => {
    const { title } = renderTokenTile({
      llm_tokens: 520088,
      llm_tokens_by_step: { curate: 52625, llm_web: 467463 },
    });

    expect(title).toContain("web search 467,463, final picks 52,625");
    expect(title).not.toContain(" in, ");
  });

  it("says input plus output for a run recorded before either was measured", () => {
    const { title } = renderTokenTile({ llm_tokens: 520088 });

    expect(title).toContain("Input plus output tokens");
    expect(title).not.toMatch(/web search|final picks| in, /);
  });

  it("answers whether cached tokens count, in every case", () => {
    const { title } = renderTokenTile({ llm_tokens: 520088 });

    expect(title).toMatch(/cached input/i);
  });
});
