import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { IssuePage } from "@/pages/issue";

const { getAsk, supportHealth, supportJobs, supportStatus, disableSupport } = vi.hoisted(() => ({
  getAsk: vi.fn().mockResolvedValue({ available: false, provider: "none" }),
  supportHealth: vi.fn(() => new Promise(() => {})),
  supportJobs: vi.fn(() => new Promise(() => {})),
  supportStatus: vi.fn(),
  disableSupport: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  // Nothing else on the page is under test, so every other request stays unanswered.
  const unanswered = Object.fromEntries(Object.keys(actual.api).map((name) => [name, () => new Promise(() => {})]));
  return {
    ...actual,
    api: {
      ...unanswered,
      supportReportZipUrl: () => "/api/support/report.zip",
      getAsk,
      supportHealth,
      supportJobs,
      supportStatus,
      disableSupport,
    },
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

  const problem = await screen.findByRole("button", { name: /rows aren't updating at all/i });
  await userEvent.click(problem);
  expect(await screen.findByRole("heading", { name: "Background jobs" })).toBeInTheDocument();

  await userEvent.click(screen.getByRole("button", { name: "Switch off" }));

  expect(await screen.findByText(/using one switches them on/i)).toBeInTheDocument();
  expect(disableSupport).toHaveBeenCalledOnce();
  // What was open closes, and nothing on screen asks again: the server would refuse it.
  expect(screen.queryByRole("heading", { name: "Background jobs" })).not.toBeInTheDocument();
  expect(problem).toHaveAttribute("aria-expanded", "false");
  expect(supportHealth).toHaveBeenCalledOnce();
  expect(supportJobs).toHaveBeenCalledOnce();
});
