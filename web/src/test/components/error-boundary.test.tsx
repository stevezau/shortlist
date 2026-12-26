import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AppRoutes } from "@/App";
import { ErrorBoundary } from "@/components/error-boundary";

// A page whose code cannot be fetched, as after an upgrade, and one that throws while drawing.
vi.mock("@/pages/login", () => {
  throw new Error("Failed to fetch dynamically imported module");
});
vi.mock("@/pages/setup", () => ({
  SetupPage: () => {
    throw new Error("boom");
  },
}));

function renderAt(path: string) {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter initialEntries={[path]}>
        <AppRoutes />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function Broken(): never {
  throw new Error("boom");
}

describe("ErrorBoundary", () => {
  // React reports every caught error on the console.
  beforeEach(() => {
    vi.spyOn(console, "error").mockImplementation(() => {});
  });
  afterEach(() => vi.restoreAllMocks());

  it("says a page that can't be fetched may be out of date, and offers a reload", async () => {
    renderAt("/login");

    expect(await screen.findByRole("alert")).toHaveTextContent("Shortlist may have been updated. Reload the page.");
    expect(screen.getByRole("button", { name: "Reload" })).toBeInTheDocument();
  });

  it("shows a page that throws while drawing as an error, not a blank screen", async () => {
    renderAt("/setup");

    expect(await screen.findByRole("alert")).toHaveTextContent("This page hit an error.");
  });

  it("tries again when the address changes", () => {
    const { rerender } = render(
      <ErrorBoundary resetKey="/a">
        <Broken />
      </ErrorBoundary>,
    );
    expect(screen.getByRole("alert")).toBeInTheDocument();

    rerender(
      <ErrorBoundary resetKey="/b">
        <p>The next page</p>
      </ErrorBoundary>,
    );

    expect(screen.getByText("The next page")).toBeInTheDocument();
  });
});
