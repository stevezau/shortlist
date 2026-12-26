import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { PlacementToggles } from "@/components/rows/editor/placement-toggles";

describe("PlacementToggles on a shared row", () => {
  it("shows the Recommended shelf as on when only the owner's half is, and one click turns it off", async () => {
    const onChange = vi.fn();
    render(<PlacementToggles placement="both" placementFriends="home" isShared users={[]} onChange={onChange} />);
    const everyoneElse = screen.getByRole("switch", { name: "Everyone else, Recommended shelf" });

    expect(screen.getByRole("switch", { name: "Just me, Recommended shelf" })).toBeChecked();
    expect(everyoneElse).toBeChecked();
    await userEvent.click(everyoneElse);

    expect(onChange).toHaveBeenCalledWith("home", "home");
  });
});
