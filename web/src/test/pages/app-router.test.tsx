import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import App from "@/App";
import type * as QueriesModule from "@/lib/queries";

// Thrown by the gate above every page, so no page's own boundary is there to catch it.
vi.mock("@/lib/queries", async (importOriginal) => ({
  ...(await importOriginal<typeof QueriesModule>()),
  useSession: () => {
    throw new Error("boom");
  },
}));

describe("App", () => {
  afterEach(() => vi.restoreAllMocks());

  it("shows our error screen, not the router's, when the app itself throws", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});

    render(<App />);

    expect(await screen.findByRole("alert")).toHaveTextContent("This page hit an error.");
  });
});
