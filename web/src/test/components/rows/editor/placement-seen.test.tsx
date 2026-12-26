import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { PlacementSeen } from "@/components/rows/editor/placement-seen";

describe("PlacementSeen, the owner's column", () => {
  it("says everyone else's rows reach the owner's shelf when theirs claim one", () => {
    render(<PlacementSeen placement="home" placementFriends="both" isShared={false} personName="sarah" />);

    expect(screen.getByText(/Everyone else’s rows show on your Recommended shelf too\./)).toBeInTheDocument();
  });

  it("does not say so when their rows are on no shelf", () => {
    render(<PlacementSeen placement="both" placementFriends="home" isShared={false} personName="sarah" />);

    expect(screen.getByText(/Your own row on/)).toBeInTheDocument();
    expect(screen.queryByText(/Everyone else’s rows/)).toBeNull();
  });
});
