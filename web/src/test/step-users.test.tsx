import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api";
import type * as ApiModule from "@/lib/api";
import type { User } from "@/lib/types";
import { StepUsers } from "@/pages/setup/step-users";
import { makeUser } from "@/test/user-fixtures";

const { getUsers, syncUsers, patchUser, setAllUsersEnabled } = vi.hoisted(
  () => ({
    getUsers: vi.fn(),
    syncUsers: vi.fn(() => Promise.resolve({})),
    patchUser: vi.fn((_id: number, _patch: unknown) => Promise.resolve()),
    setAllUsersEnabled: vi.fn((_enabled: boolean) =>
      Promise.resolve({ updated: 1, cleaned: 0, enabled: true }),
    ),
  }),
);

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      getUsers: () => getUsers(),
      syncUsers: () => syncUsers(),
      patchUser: (id: number, patch: unknown) => patchUser(id, patch),
      setAllUsersEnabled: (enabled: boolean) => setAllUsersEnabled(enabled),
    },
  };
});

const SARAH: User = makeUser({ id: 4, history_depth: 120 });

function renderStep() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <StepUsers />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("StepUsers select all/none", () => {
  beforeEach(() => {
    getUsers.mockReset();
    syncUsers.mockClear();
    setAllUsersEnabled.mockReset();
    setAllUsersEnabled.mockResolvedValue({
      updated: 1,
      cleaned: 0,
      enabled: true,
    });
  });

  it("lets you Select all immediately after Select none, without waiting for the request", async () => {
    getUsers.mockResolvedValue([{ ...SARAH, enabled: true }]);
    // "Select none" runs slow server-side Plex cleanup — model it as an in-flight (never-resolving)
    // request so the button state can't rely on it settling.
    setAllUsersEnabled.mockImplementation((enabled: boolean) =>
      enabled === false
        ? new Promise<{ updated: number; cleaned: number; enabled: boolean }>(
            () => {},
          )
        : Promise.resolve({ updated: 1, cleaned: 0, enabled: true }),
    );
    renderStep();

    const selectNone = await screen.findByRole("button", {
      name: /Select none/i,
    });
    await userEvent.click(selectNone);
    expect(setAllUsersEnabled).toHaveBeenCalledWith(false);

    // Everyone is now optimistically off, so Select all must be live even though the disable request
    // is still in flight (the old code gated on isPending and left it dead), and Select none is the no-op.
    const selectAll = screen.getByRole("button", { name: /Select all/i });
    await waitFor(() => expect(selectAll).not.toBeDisabled());
    expect(selectNone).toBeDisabled();

    await userEvent.click(selectAll);
    expect(setAllUsersEnabled).toHaveBeenCalledWith(true);
  });
});

describe("StepUsers — the owner's own line", () => {
  beforeEach(() => {
    getUsers.mockReset();
    syncUsers.mockClear();
    patchUser.mockReset();
    setAllUsersEnabled.mockClear();
  });

  const OWNER: User = {
    ...SARAH,
    id: 9,
    username: "steve",
    slug: "steve",
    user_type: "owner",
    restricted: false,
  };

  it("always carries the caveat the owner cannot opt out of", async () => {
    getUsers.mockResolvedValue([SARAH, OWNER]);
    renderStep();

    expect(
      await screen.findByText("Server owner"),
    ).toBeInTheDocument();
    expect(screen.getByText(/Plex can.t hide rows from the server owner/i)).toBeInTheDocument();
  });

  it("offers the fix here rather than pointing at a page the owner has no reason to visit", async () => {
    // Issue #85. This step used to end with "look for You see everyone's rows on the Users page" —
    // homework, handed out during setup, for a problem that only becomes visible in Plex days later.
    // The reporter was told twice, never went to Users, and filed a bug about 22 rows on their shelf.
    // A forward reference is not a remedy; the remedy has to happen where the owner already is.
    getUsers.mockResolvedValue([SARAH, OWNER]);
    renderStep();

    expect(
      await screen.findByText(/watch on a second Plex account instead/i),
    ).toBeInTheDocument();
    expect(screen.queryByText(/on the Users page/i)).not.toBeInTheDocument();

    // And it is the real transfer flow, opened in place — not a link that would bounce off the setup
    // gate, and not a second copy of it.
    await userEvent.click(
      screen.getByRole("button", { name: /set that up now/i }),
    );
    expect(
      await screen.findByText(/create the account in plex/i, {}, { timeout: 3000 }),
    ).toBeInTheDocument();
  });
});

describe("StepUsers — reasons and the quiet header", () => {
  beforeEach(() => {
    getUsers.mockReset();
    syncUsers.mockClear();
    setAllUsersEnabled.mockClear();
  });

  it("gives every switched-off person a reason and drops the empty History column", async () => {
    getUsers.mockResolvedValue([
      { ...SARAH, enabled: true },
      { ...SARAH, id: 5, username: "kid", slug: "kid", restricted: true, enabled: false },
      { ...SARAH, id: 6, username: "steve", slug: "steve", user_type: "owner", enabled: false },
      { ...SARAH, id: 7, username: "jess", slug: "jess", enabled: false },
    ]);
    renderStep();

    expect(await screen.findByText(/This is you\. Switch on to get a row of your own/)).toBeInTheDocument();
    expect(screen.getByText(/Has a Plex restriction profile/)).toBeInTheDocument();
    expect(screen.getByText(/Off: no row/)).toBeInTheDocument();
    expect(screen.queryByText("History")).not.toBeInTheDocument();
    expect(screen.queryByText("unknown yet")).not.toBeInTheDocument();
  });
});

describe("StepUsers when the people could not be read", () => {
  beforeEach(() => {
    getUsers.mockReset().mockResolvedValue([]);
    syncUsers.mockReset();
  });

  it("shows the error and does not say the server has no users", async () => {
    syncUsers.mockRejectedValue(new ApiError(502, "plex.tv timed out"));
    renderStep();

    expect(await screen.findByRole("alert")).toHaveTextContent("plex.tv timed out");
    expect(screen.queryByText("No users found")).toBeNull();
  });

  it("says a queued sync has not run yet", async () => {
    syncUsers.mockResolvedValue({ added: 0, updated: 0, total: 0, queued: true });
    renderStep();

    expect(await screen.findByText(/Not refreshed yet/)).toBeInTheDocument();
    expect(screen.queryByText("No users found")).toBeNull();
  });

  it("keeps No users found for a sync that finished and returned nobody", async () => {
    syncUsers.mockResolvedValue({ added: 0, updated: 0, total: 0, queued: false });
    renderStep();

    expect(await screen.findByText("No users found")).toBeInTheDocument();
  });
});
