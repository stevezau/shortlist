import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";

import { SettingDisclosure } from "@/components/settings/setting-disclosure";

/** The AI web search panel's shape: it starts open while on, and holds the switch that turns it off. */
function Panel({ startsOn }: { startsOn: boolean }) {
  const [on, setOn] = useState(startsOn);
  return (
    <SettingDisclosure title="AI web search" defaultOpen={on}>
      <button type="button" onClick={() => setOn((v) => !v)}>
        {on ? "Turn off" : "Turn on"}
      </button>
    </SettingDisclosure>
  );
}

function renderPanel(startsOn: boolean) {
  render(
    <MemoryRouter>
      <Panel startsOn={startsOn} />
    </MemoryRouter>,
  );
  return screen.getByRole("group");
}

describe("SettingDisclosure", () => {
  it("stays open when the switch inside it is turned off", async () => {
    const details = renderPanel(true);
    expect(details).toHaveAttribute("open");

    await userEvent.click(screen.getByRole("button", { name: "Turn off" }));

    expect(screen.getByRole("button", { name: "Turn on" })).toBeInTheDocument();
    expect(details).toHaveAttribute("open");
  });

  it("starts shut, and opens and shuts from its heading", async () => {
    const details = renderPanel(false);
    expect(details).not.toHaveAttribute("open");

    await userEvent.click(screen.getByText("AI web search"));
    expect(details).toHaveAttribute("open");

    await userEvent.click(screen.getByText("AI web search"));
    expect(details).not.toHaveAttribute("open");
  });

  it("opens when openWhen turns true after it rendered closed, and can be closed again", async () => {
    const ui = (openWhen: boolean) => (
      <MemoryRouter>
        <SettingDisclosure title="AI use" openWhen={openWhen}>
          Limits
        </SettingDisclosure>
      </MemoryRouter>
    );
    const { rerender } = render(ui(false));
    const details = screen.getByRole("group");
    expect(details).not.toHaveAttribute("open");

    rerender(ui(true));
    expect(details).toHaveAttribute("open");

    await userEvent.click(screen.getByText("AI use"));
    await waitFor(() => expect(details).not.toHaveAttribute("open"));
    // Still true on the next render: it must not spring back open.
    rerender(ui(true));
    expect(details).not.toHaveAttribute("open");
  });
});
