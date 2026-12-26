import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { AcquisitionClaims } from "@/components/requests/request-sections";
import { ApiError } from "@/lib/api";
import type * as ApiModule from "@/lib/api";

const listAcquisitionClaims = vi.fn();

vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof ApiModule>()),
  api: { listAcquisitionClaims: () => listAcquisitionClaims() },
}));

function renderClaims() {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <AcquisitionClaims />
    </QueryClientProvider>,
  );
}

describe("AcquisitionClaims when the list can't be loaded", () => {
  beforeEach(() => listAcquisitionClaims.mockReset());

  it("says so and reads the list again on request", async () => {
    listAcquisitionClaims
      .mockRejectedValueOnce(new ApiError(500, "The database is busy."))
      .mockResolvedValue({ items: [{ id: 1, title: "A Made-up Film", destination: "Radarr", review_token: "t" }] });
    renderClaims();

    expect(await screen.findByRole("alert")).toHaveTextContent("The database is busy.");
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));

    expect(await screen.findByText("A Made-up Film")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});
