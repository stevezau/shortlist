import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { WhatsNewDialog } from "@/components/layout/whats-new-dialog";
import type * as ApiModule from "@/lib/api";

const { markWhatsNewSeen } = vi.hoisted(() => ({ markWhatsNewSeen: vi.fn() }));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      getWhatsNew: () =>
        Promise.resolve({
          releases: [{ version: "1.2.0", published_at: "2026-12-01T00:00:00Z", notes: "Notes", url: "https://example.com" }],
        }),
      markWhatsNewSeen,
    },
  };
});

// The chunk the dialog loads lazily, gone the way it is after an upgrade under an open tab.
vi.mock("@/components/layout/release-notes", () => ({
  get ReleaseNotes(): never {
    throw new Error("Failed to fetch dynamically imported module");
  },
}));

afterEach(() => vi.restoreAllMocks());

describe("a release notes chunk that fails to load", () => {
  it("takes away the pop-up only, and leaves the notes unread", async () => {
    // React reports every caught error to the console.
    const reported = vi.spyOn(console, "error").mockImplementation(() => {});
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });

    render(
      <QueryClientProvider client={client}>
        <p>the page</p>
        <WhatsNewDialog />
      </QueryClientProvider>,
    );

    await waitFor(() => expect(reported).toHaveBeenCalled());
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.getByText("the page")).toBeInTheDocument();
    expect(markWhatsNewSeen).not.toHaveBeenCalled();
  });
});
