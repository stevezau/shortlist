import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { StepWelcome } from "@/pages/setup/step-welcome";

describe("StepWelcome", () => {
  it("says what the wizard needs and offers Get started", () => {
    render(<StepWelcome data={{}} update={vi.fn()} next={vi.fn()} complete={vi.fn()} />);

    expect(screen.getByText(/You need a Plex server with Plex Pass, and a free TMDB key/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Get started" })).toBeInTheDocument();
  });
});
