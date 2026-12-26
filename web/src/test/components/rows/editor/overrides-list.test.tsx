import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";

import { OverridesList } from "@/components/rows/editor/overrides-list";

describe("OverridesList", () => {
  it("links to the settings section that holds the defaults it lists", () => {
    render(
      <MemoryRouter>
        <OverridesList onTarget={() => {}} />
      </MemoryRouter>,
    );

    expect(screen.getByRole("link", { name: "Settings", hidden: true })).toHaveAttribute(
      "href",
      "/settings/defaults#refresh",
    );
  });
});
