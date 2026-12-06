import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { StatusCell, StatusRow, StatusStrip } from "@/components/status-strip";
import { GroupedPicks } from "@/components/user-detail/grouped-picks";
import type { Pick } from "@/lib/types";

describe("GroupedPicks provenance line", () => {
  it("shows the full provenance in the title, joined with a comma, and keeps the card height", () => {
    const pick = {
      rank: 1,
      title: "The Sandman",
      reason: "Because you watched The Pitt",
      rating_key: "1",
      sources: ["tmdb_similar"],
      affinity: 1.0,
    } as unknown as Pick;
    render(
      <QueryClientProvider client={new QueryClient()}>
        <GroupedPicks picks={[pick]} collapseAfter={10} />
      </QueryClientProvider>,
    );
    const line = screen.getByText("suggested by TMDB, close match");
    expect(line).toHaveAttribute("title", "suggested by TMDB, close match");
    expect(line).toHaveClass("line-clamp-2", "min-h-8");
  });
});

describe("StatusRow", () => {
  it("stacks one cell per row on a phone and goes two across from sm", () => {
    render(
      <StatusStrip label="Status">
        <StatusRow>
          <StatusCell label="A" value="1" />
        </StatusRow>
      </StatusStrip>,
    );
    const row = screen.getByText("A").closest(".grid");
    expect(row).toHaveClass("grid-cols-1", "sm:grid-cols-2");
    expect(row).not.toHaveClass("grid-cols-2");
  });
});
