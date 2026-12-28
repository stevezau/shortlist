/**
 * Next on the Users step waits for the first sync to switch everyone on.
 *
 * Mounted through the setup page: leaving early unmounts the step, and only the page's own Next can do that.
 */
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { api, ApiError } from "@/lib/api";
import type { SetupState } from "@/lib/types";
import { SetupPage } from "@/pages/setup";
import { renderWithProviders } from "@/test/support/render-app";
import { makeUser } from "@/test/support/user-fixtures";

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      ...actual.api,
      getSession: vi.fn(),
      getSetupState: vi.fn(),
      putSetupState: vi.fn(),
      getUsers: vi.fn(),
      syncUsers: vi.fn(),
      setAllUsersEnabled: vi.fn(),
    },
  };
});
vi.mock("@/pages/setup/step-customize", () => ({ StepCustomize: () => <p>the rows step</p> }));

const next = () => screen.findByRole("button", { name: "Next" });
let people = [makeUser({ enabled: false })];

beforeEach(() => {
  people = [];
  vi.mocked(api.getSession).mockResolvedValue({ authenticated: true, login_required: true, sso_name: null } as never);
  vi.mocked(api.getSetupState).mockResolvedValue({ step: 4, state: {}, completed: false });
  vi.mocked(api.putSetupState).mockImplementation(async (state: SetupState) => state);
  vi.mocked(api.getUsers).mockImplementation(async () => people);
  vi.mocked(api.setAllUsersEnabled).mockReset().mockResolvedValue({ updated: 1, cleaned: 0, enabled: true } as never);
});

it("keeps Next closed until the people are read and switched on", async () => {
  let answer = () => {};
  vi.mocked(api.syncUsers).mockReturnValue(
    new Promise((resolve) => {
      answer = () => {
        people = [makeUser({ enabled: false })];
        resolve({ added: 1, updated: 0, total: 1, queued: false } as never);
      };
    }),
  );
  renderWithProviders(<SetupPage />);

  expect(await next()).toBeDisabled();
  expect(screen.getByText("Next unlocks when everyone has loaded")).toBeInTheDocument();
  answer();

  await waitFor(async () => expect(await next()).toBeEnabled());
  expect(api.setAllUsersEnabled).toHaveBeenCalledExactlyOnceWith(true);
  await userEvent.click(await next());
  expect(await screen.findByText("the rows step")).toBeInTheDocument();
});

it("keeps Next closed while everyone is still being switched on", async () => {
  people = [makeUser({ enabled: false })];
  vi.mocked(api.syncUsers).mockResolvedValue({ added: 1, updated: 0, total: 1, queued: false } as never);
  let saved = () => {};
  vi.mocked(api.setAllUsersEnabled).mockReturnValue(
    new Promise((resolve) => {
      saved = () => resolve({ updated: 1, cleaned: 0, enabled: true } as never);
    }),
  );
  renderWithProviders(<SetupPage />);

  await waitFor(() => expect(api.setAllUsersEnabled).toHaveBeenCalledOnce());
  expect(await next()).toBeDisabled();
  saved();

  await waitFor(async () => expect(await next()).toBeEnabled());
});

it("opens Next when plex.tv can't be read, so nobody is stuck in setup", async () => {
  vi.mocked(api.syncUsers).mockRejectedValue(new ApiError(502, "plex.tv timed out"));
  renderWithProviders(<SetupPage />);

  expect(await screen.findByRole("alert")).toHaveTextContent("plex.tv timed out");
  expect(await next()).toBeEnabled();
});
