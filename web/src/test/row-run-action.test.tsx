import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";

import { RowRunAction } from "@/components/rows/row-run-action";
import type { Collection } from "@/lib/types";

describe("RowRunAction", () => {
  it("shows why a switched-off row can't be run somewhere that can be hovered", () => {
    render(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter>
          <RowRunAction collection={{ id: 1, name: "Hidden Gems", enabled: false } as Collection} />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    const button = screen.getByRole("button", { name: "Run Hidden Gems now" });
    expect(button).toBeDisabled();
    // Disabled buttons take no pointer events, so the reason has to be on something around it.
    expect(screen.getByTitle("This row is off. Turn it on to run it.")).toContainElement(button);
    expect(button).not.toHaveAttribute("title");
  });
});
