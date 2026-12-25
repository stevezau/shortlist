import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { IssuePage } from "@/pages/issue";

const { supportStatus, disableSupport } = vi.hoisted(() => ({
  supportStatus: vi.fn(),
  disableSupport: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  // Nothing else on the page is under test, so every other request stays unanswered.
  const unanswered = Object.fromEntries(Object.keys(actual.api).map((name) => [name, () => new Promise(() => {})]));
  return {
    ...actual,
    api: { ...unanswered, supportReportZipUrl: () => "/api/support/report.zip", supportStatus, disableSupport },
  };
});

it("switches Support Mode off", async () => {
  const off = { enabled: false, expires_at: null, seconds_remaining: 0 };
  supportStatus.mockResolvedValue({ enabled: true, expires_at: "2026-08-06T09:00:00Z", seconds_remaining: 3600 });
  disableSupport.mockImplementation(async () => {
    supportStatus.mockResolvedValue(off);
    return off;
  });
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <IssuePage />
      </MemoryRouter>
    </QueryClientProvider>,
  );

  await userEvent.click(await screen.findByRole("button", { name: "Switch off" }));

  expect(await screen.findByRole("button", { name: "Switch on the checks" })).toBeInTheDocument();
  expect(disableSupport).toHaveBeenCalledOnce();
});
