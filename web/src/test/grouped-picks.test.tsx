import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { GroupedPicks } from "@/components/user-detail/grouped-picks";
import { userPick } from "@/test/user-detail-fixtures";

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
