/**
 * Finishing the wizard goes where the link said.
 *
 * Mounted through `AppRoutes`, because the redirect that used to swallow the destination came from the
 * app gate and the setup page together, not from the step that was clicked.
 */
import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router";
import { beforeAll, beforeEach, expect, it, vi } from "vitest";

import { AppRoutes } from "@/App";
import type * as ApiModule from "@/lib/api";
import { api, ApiError } from "@/lib/api";
import { testClient } from "@/test/support/render-app";

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      ...actual.api,
      getSession: vi.fn(),
      getSetupState: vi.fn(),
      putSetupState: vi.fn(),
      getRun: vi.fn(),
      getUsers: vi.fn(),
    },
  };
});

// Stands in for the signed-in app, so nothing past the gate needs a server.
vi.mock("@/components/layout/app-shell", () => ({ AppShell: () => <p>the app</p> }));

function Where() {
  const location = useLocation();
  return <output data-testid="where">{location.pathname + location.hash}</output>;
}

function openFinishedWizard() {
  render(
    <QueryClientProvider client={testClient()}>
      <MemoryRouter initialEntries={["/setup"]}>
        <AppRoutes />
        <Where />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const unfinished = { step: 6, state: { first_run_id: 42 }, completed: false };
const where = () => screen.getByTestId("where").textContent;

// The page is fetched when it is first shown, which on a busy machine takes longer than a query waits.
beforeAll(() => import("@/pages/setup"));

beforeEach(() => {
  vi.mocked(api.getSession).mockResolvedValue({ authenticated: true, login_required: true, sso_name: null } as never);
  // One answer, then silence: the destination must not depend on a second read landing in time.
  vi.mocked(api.getSetupState).mockReset().mockResolvedValueOnce(unfinished).mockImplementation(() => new Promise(() => {}));
  vi.mocked(api.putSetupState).mockReset().mockResolvedValue({ ...unfinished, completed: true });
  vi.mocked(api.getRun).mockResolvedValue({ id: 42, status: "ok", users: [], shared_rows: [] } as never);
  vi.mocked(api.getUsers).mockResolvedValue([]);
});

it.each([
  ["Open Rows", "/rows"],
  ["Set up requests", "/settings/requests#requests"],
  ["Go to dashboard", "/"],
])("%s lands on %s", async (button, path) => {
  openFinishedWizard();

  await userEvent.click(await screen.findByRole("button", { name: button }));

  expect(await screen.findByText("the app")).toBeInTheDocument();
  await waitFor(() => expect(where()).toBe(path));
});

it("stays in the wizard and says why when the server refuses to finish setup", async () => {
  vi.mocked(api.putSetupState).mockRejectedValue(new ApiError(409, "No people are synced yet."));
  openFinishedWizard();

  await userEvent.click(await screen.findByRole("button", { name: "Open Rows" }));

  expect(await screen.findByRole("alert")).toHaveTextContent("No people are synced yet.");
  expect(where()).toBe("/setup");
});
