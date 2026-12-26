/** One page header everywhere: a title, one line under it, and the actions on the right. */

import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { PageHeader } from "@/components/page-header";

describe("PageHeader", () => {
  it("renders the title as the page's h1, with the subtitle and actions beside it", () => {
    render(
      <PageHeader
        title="Rows"
        subtitle="The strips Shortlist builds on your users’ Plex home screens."
        actions={<button type="button">Add a row</button>}
      />,
    );

    expect(screen.getByRole("heading", { level: 1, name: "Rows" })).toBeInTheDocument();
    expect(screen.getByText(/strips Shortlist builds/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Add a row" })).toBeInTheDocument();
  });

  it("accepts a rich title, so a row name can carry its placeholder chips", () => {
    render(
      <PageHeader
        title={
          <>
            Rename <span data-testid="chip">library name</span>
          </>
        }
      />,
    );

    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Rename library name");
    expect(screen.getByTestId("chip")).toBeInTheDocument();
  });

  it("leaves out the actions slot when there are none", () => {
    const { container } = render(<PageHeader title="Settings" />);

    expect(container.querySelector("header")?.children).toHaveLength(1);
  });
});
