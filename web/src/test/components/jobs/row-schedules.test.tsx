import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { RowSchedules } from "@/components/jobs/row-schedules";
import { api } from "@/lib/api";
import type * as ApiModule from "@/lib/api";

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return { ...actual, api: { ...actual.api, getSchedule: vi.fn() } };
});

function renderSchedules() {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <RowSchedules />
    </QueryClientProvider>,
  );
}

describe("RowSchedules before it has a list", () => {
  it("has the same heading while loading and after a failure", async () => {
    vi.mocked(api.getSchedule).mockReturnValueOnce(new Promise(() => {}));
    renderSchedules();
    expect(screen.getByText(/built on their own schedule/)).toBeInTheDocument();

    vi.mocked(api.getSchedule).mockRejectedValueOnce(new Error("down"));
    renderSchedules();
    await screen.findByRole("alert");
    expect(screen.getAllByText(/built on their own schedule/)).toHaveLength(2);
  });
});
