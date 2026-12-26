import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { GroupedPicks } from "@/components/user-detail/grouped-picks";
import { userPick } from "@/test/support/user-detail-fixtures";

describe("GroupedPicks", () => {
  it("keeps rank order across seeds and gives each poster its own reason", () => {
    render(
      <GroupedPicks
        collapseAfter={10}
        picks={[
          userPick(1),
          userPick(2, { seed_title: "Breaking Bad" }),
          userPick(3),
          userPick(4, { seed_title: null }),
        ]}
      />,
    );

    expect(screen.queryByRole("heading", { level: 3 })).toBeNull();
    const cards = screen.getAllByRole("listitem");
    expect(cards.map((c) => c.textContent)).toEqual([
      expect.stringContaining("Title 1"),
      expect.stringContaining("Title 2"),
      expect.stringContaining("Title 3"),
      expect.stringContaining("Title 4"),
    ]);
    expect(cards[0]).toHaveTextContent("Because you watched GoodFellas");
    expect(cards[1]).toHaveTextContent("Because you watched Breaking Bad");
    expect(cards[2]).toHaveTextContent("Because you watched GoodFellas");
    expect(cards[3]).not.toHaveTextContent("Because you watched");
    expect(screen.queryByText("Also picked")).toBeNull();
  });

  it("collapses to the first N and expands on request", async () => {
    render(<GroupedPicks collapseAfter={2} picks={[userPick(1), userPick(2), userPick(3)]} />);

    expect(screen.queryByText("Title 3")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Show all 3 titles" }));
    expect(screen.getByText("Title 3")).toBeInTheDocument();
  });
});

describe("GroupedPicks provenance line", () => {
  it("shows the full provenance in the title, joined with a comma, and keeps the card height", () => {
    const pick = userPick(1, { reason: "Because you watched The Pitt", affinity: 1 });
    render(<GroupedPicks picks={[pick]} collapseAfter={10} />);
    const line = screen.getByText("suggested by TMDB, close match");
    expect(line).toHaveAttribute("title", "suggested by TMDB, close match");
    expect(line).toHaveClass("line-clamp-2", "min-h-8");
  });
});

describe("GroupedPicks for a pick nothing suggested", () => {
  it.each([
    ["requests", "They asked for this", "they asked for it"],
    ["watchlist", "On their watchlist", "it's on their watchlist"],
  ])("says why a %s pick is there once", (source, reason, repeated) => {
    const pick = userPick(1, { reason: "", seed_title: null, sources: [source], affinity: undefined });
    render(<GroupedPicks picks={[pick]} collapseAfter={10} />);
    expect(screen.getByText(reason)).toBeInTheDocument();
    expect(screen.queryByText(repeated)).toBeNull();
  });
});
