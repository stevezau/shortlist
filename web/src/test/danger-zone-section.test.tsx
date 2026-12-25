import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";

import { DangerZoneSection } from "@/components/settings/danger-zone-section";

describe("DangerZoneSection", () => {
  it("says what the uninstall removes in one sentence, and where it happens on the next line", () => {
    render(
      <MemoryRouter>
        <DangerZoneSection />
      </MemoryRouter>,
    );
    const text = screen.getByText(/Removes Shortlist from Plex\./);
    expect(text.textContent).toContain(
      "Removes Shortlist from Plex. It deletes every Shortlist collection and label, puts everyone’s share settings back the way they were, and turns off every row so nothing rebuilds.",
    );
    expect(text.querySelector("br")).not.toBeNull();
    expect(text.textContent).not.toContain("Plex:");
  });
});
