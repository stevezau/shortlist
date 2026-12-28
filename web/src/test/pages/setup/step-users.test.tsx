import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api";
import type * as ApiModule from "@/lib/api";
import type { User } from "@/lib/types";
import type { StepProps } from "@/pages/setup/step-props";
import { StepUsers } from "@/pages/setup/step-users";
import { makeUser } from "@/test/support/user-fixtures";

const { getUsers, syncUsers, patchUser, setAllUsersEnabled, listHomeUsers } = vi.hoisted(
  () => ({
    listHomeUsers: vi.fn(() => Promise.resolve([] as unknown[])),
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
      listHomeUsers: () => listHomeUsers(),
      syncUsers: () => syncUsers(),
      patchUser: (id: number, patch: unknown) => patchUser(id, patch),
      setAllUsersEnabled: (enabled: boolean) => setAllUsersEnabled(enabled),
    },
  };
});

const SARAH: User = makeUser({ id: 4, history_depth: 120 });

const update = vi.fn();

function renderStep(data: StepProps["data"] = {}) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <StepUsers data={data} update={update} next={vi.fn()} complete={vi.fn()} />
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

  it("says nothing about other people's rows when there are no other people", async () => {
    getUsers.mockResolvedValue([OWNER]);
    renderStep();

    expect(await screen.findByRole("switch", { name: "Give steve a row" })).toBeInTheDocument();
    expect(screen.queryByText("Server owner")).not.toBeInTheDocument();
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

describe("StepUsers — moving to a watching account", () => {
  const ADULT: User = { ...SARAH, user_type: "managed", plex_account_id: 77, username: "steve-tv", slug: "steve-tv" };
  const OWNER: User = { ...SARAH, id: 9, username: "steve", slug: "steve", user_type: "owner", restricted: false };

  beforeEach(() => {
    getUsers.mockReset().mockResolvedValue([{ ...ADULT, enabled: true }, OWNER]);
    patchUser.mockReset().mockResolvedValue(undefined);
    listHomeUsers.mockReset().mockResolvedValue([
      { plex_account_id: 77, title: "Steve TV", protected: false, already_a_shortlist_user: false },
    ]);
  });

  it("can pick an account the first sync switched on, and re-reads the list when someone is switched", async () => {
    renderStep();
    await userEvent.click(await screen.findByRole("button", { name: /set that up now/i }));

    expect(await screen.findByRole("radio", { name: /steve tv/i }, { timeout: 3000 })).toBeEnabled();
    const before = listHomeUsers.mock.calls.length;
    await userEvent.click(screen.getByRole("switch", { name: /steve-tv/i }));

    await waitFor(() => expect(listHomeUsers.mock.calls.length).toBeGreaterThan(before));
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
      { ...SARAH, id: 5, username: "kid", slug: "kid", restricted: true, restriction_profile: "teen", enabled: false },
      { ...SARAH, id: 6, username: "steve", slug: "steve", user_type: "owner", enabled: false },
      { ...SARAH, id: 7, username: "jess", slug: "jess", enabled: false },
    ]);
    renderStep();

    expect(await screen.findByText(/This is you\. Switch on to get a row of your own/)).toBeInTheDocument();
    expect(screen.getByText(/No row: their Plex restriction profile \(Teen\)/)).toBeInTheDocument();
    expect(screen.getByRole("switch", { name: "Give kid a row" })).toBeDisabled();
    expect(screen.getByText(/Off: no row/)).toBeInTheDocument();
    expect(screen.queryByText("History")).not.toBeInTheDocument();
  });

  it("does not blame a restriction profile the account does not have", async () => {
    getUsers.mockResolvedValue([{ ...SARAH, restricted: true, restriction_profile: "", enabled: false }]);
    renderStep();

    expect(await screen.findByText("Off: no row.")).toBeInTheDocument();
    expect(screen.queryByText(/Plex restriction profile/)).not.toBeInTheDocument();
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

// The wizard mounts the step afresh on Back and on a refresh, so "done once" has to be saved.
describe("StepUsers — everyone is pre-selected once per setup", () => {
  beforeEach(() => {
    update.mockReset();
    getUsers.mockReset();
    syncUsers.mockReset().mockResolvedValue({});
    setAllUsersEnabled.mockReset().mockResolvedValue({ updated: 1, cleaned: 0, enabled: true });
  });

  it("switches everyone on at the first visit and records it", async () => {
    getUsers.mockResolvedValue([{ ...SARAH, enabled: false }]);
    renderStep();

    await waitFor(() => expect(update).toHaveBeenCalledWith({ users_preselected: true }));
    expect(setAllUsersEnabled).toHaveBeenCalledExactlyOnceWith(true);
  });

  it("changes nobody when someone is already on, and records it", async () => {
    getUsers.mockResolvedValue([{ ...SARAH, enabled: true }]);
    renderStep();

    await waitFor(() => expect(update).toHaveBeenCalledWith({ users_preselected: true }));
    expect(setAllUsersEnabled).not.toHaveBeenCalled();
  });

  it("leaves everyone off on a return after Select none", async () => {
    getUsers.mockResolvedValue([{ ...SARAH, enabled: false }]);
    renderStep({ users_preselected: true });

    // Select all is live only once the list is on screen, so the effect has had its chance.
    await waitFor(() => expect(screen.getByRole("button", { name: "Select all" })).toBeEnabled());
    await waitFor(() => expect(syncUsers).toHaveBeenCalled());
    await act(() => Promise.resolve());

    expect(setAllUsersEnabled).not.toHaveBeenCalled();
  });

  it("does not record a pre-selection that was refused", async () => {
    getUsers.mockResolvedValue([{ ...SARAH, enabled: false }]);
    setAllUsersEnabled.mockRejectedValue(new ApiError(500, "no"));
    renderStep();

    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(update).not.toHaveBeenCalled();
  });
});

describe("StepUsers — who is what", () => {
  it("says managed account and little history by the name, with no Type column", async () => {
    getUsers.mockResolvedValue([{ ...SARAH, user_type: "managed", cold_start: true, enabled: true }]);
    renderStep();

    expect(await screen.findByText("Managed account")).toBeInTheDocument();
    expect(screen.getByText("Little history")).toHaveClass("text-warning");
    expect(screen.queryByRole("columnheader", { name: "Type" })).not.toBeInTheDocument();
  });
});
