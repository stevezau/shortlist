import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";

import { AskAnswer } from "@/components/ask/ask-answer";
import appShell from "@/components/layout/app-shell.tsx?raw";

/** Every address in the sidebar's `NAV_ITEMS`, which the component does not export. */
const SIDEBAR = [...(/const NAV_ITEMS[^=]*=\s*\[([\s\S]*?)\n\];/.exec(appShell)?.[1] ?? "").matchAll(/\bto: "([^"]+)"/g)]
  .map((match) => match[1] ?? "");

describe("AskAnswer", () => {
  it("reads the sidebar's pages", () => {
    expect(SIDEBAR).toContain("/rows");
    expect(SIDEBAR.length).toBeGreaterThan(5);
  });

  it.each(SIDEBAR)("links to the sidebar page %s", (to) => {
    render(
      <MemoryRouter>
        <AskAnswer markdown={`[that page](${to})`} onNavigate={() => undefined} />
      </MemoryRouter>,
    );

    expect(screen.getByRole("link", { name: "that page" })).toHaveAttribute("href", to);
  });

  it("links to the docs in a new tab", () => {
    const page = "https://shortlistapp.dev/guides/single-sign-on/#connect-your-account";
    render(<AskAnswer markdown={`[the guide](${page})`} onNavigate={() => undefined} />);

    const link = screen.getByRole("link", { name: "the guide" });
    expect(link).toHaveAttribute("href", page);
    expect(link).toHaveAttribute("target", "_blank");
  });

  it.each([
    "https://shortlistapp.dev/guides/?who=sarah",
    "https://shortlistapp.dev.example.com/guides/",
    "http://shortlistapp.dev/guides/",
  ])("does not link to %s", (address) => {
    render(<AskAnswer markdown={`[the guide](${address})`} onNavigate={() => undefined} />);

    expect(screen.getByText("the guide")).toBeInTheDocument();
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
  });
});
