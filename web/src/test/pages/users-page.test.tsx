import type { QueryClient } from "@tanstack/react-query";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import { queryKeys } from "@/lib/queries";
import type { AccountPrivacy, Collection, PrivacyStatus, RowSources, User, UserPatch } from "@/lib/types";
import { UsersPage } from "@/pages/users";
import { fullCollection } from "@/test/support/collection-builders";
import { renderWithProviders, testClient } from "@/test/support/render-app";
import { makeUser } from "@/test/support/user-fixtures";

const { toastSuccess, toastError, toastDismiss } = vi.hoisted(() => ({
  toastSuccess: vi.fn(),
  toastError: vi.fn(),
  toastDismiss: vi.fn(),
}));

vi.mock("sonner", () => ({
  toast: {
    success: toastSuccess,
    loading: vi.fn(),
    error: toastError,
    dismiss: toastDismiss,
  },
}));

const {
  getSettings,
  getUsers,
  getRequestRowSources,
  getPrivacyStatus,
  listCollections,
  patchUser,
  removeUser,
  setAllUsersEnabled,
  syncUsers,
} = vi.hoisted(() => ({
  getSettings: vi.fn(),
  getUsers: vi.fn(),
  getRequestRowSources: vi.fn(),
  getPrivacyStatus: vi.fn(),
  listCollections: vi.fn(),
  patchUser: vi.fn(),
  removeUser: vi.fn(),
  syncUsers: vi.fn(() =>
    Promise.resolve({ added: 1, updated: 48, total: 49, queued: false }),
  ),
  setAllUsersEnabled: vi.fn((_enabled: boolean) =>
    Promise.resolve({ updated: 1, cleaned: 0, enabled: true }),
  ),
}));

/** GET /api/requests/row-sources, reduced to what a person's request status reads: who is linked to
 *  Overseerr and which sources are connected at all. */
function sources(
  people: { user_id: number; linked: boolean; ready: number }[],
  states: Partial<Record<"overseerr" | "radarr" | "sonarr", "connected" | "unreachable" | "off">> = {},
): RowSources {
  return {
    complete: true,
    problems: [],
    overseerr: "connected",
    radarr: "off",
    sonarr: "off",
    ...states,
    seerr_requests: 0,
    seerr_requesters: 0,
    seerr_linked: people.filter((p) => p.linked).length,
    servers: [],
    tagged_movies: 0,
    tagged_shows: 0,
    tags: [],
    people: people.map((p) => ({ ...p, display_name: "" })),
  };
}

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      getSettings: () => getSettings(),
      getUsers: () => getUsers(),
      getNotifications: () => Promise.reject(new Error("no notifications")),
      getRequestRowSources: (pattern: string) => getRequestRowSources(pattern),
      getPrivacyStatus: () => getPrivacyStatus(),
      listCollections: () => listCollections(),
      patchUser: (id: number, patch: UserPatch) => patchUser(id, patch),
      removeUser: (id: number) => removeUser(id),
      setAllUsersEnabled: (enabled: boolean) => setAllUsersEnabled(enabled),
      syncUsers: () => syncUsers(),
    },
  };
});

const SARAH: User = makeUser({ id: 4, history_depth: 120 });

const MIKE: User = { ...SARAH, id: 5, username: "mike", slug: "mike" };

/** A run that saw other people's rows through the blank-named accounts `privacy()` builds. */
function sawRows(): PrivacyStatus["enforcement"] {
  return { unhideable_measured: true, unhideable: { "": [1] }, unchecked: [] } as unknown as PrivacyStatus["enforcement"];
}

/** GET /api/privacy/status with one account per entry, matched to a person by `user_id`. */
function privacy(accounts: { user_id: number; state: AccountPrivacy["state"]; missing?: string[] }[]): PrivacyStatus {
  return {
    accounts: accounts.map(
      ({ user_id, state, missing = [] }) =>
        ({
          account_id: 500 + user_id,
          display_name: "",
          hides: [],
          manage_sharing: true,
          missing,
          other_conditions: [],
          restriction_profile: state === "refused_by_plex" ? "older_kid" : "",
          should_hide: missing,
          slug: "",
          state,
          user: "",
          user_id,
          user_type: "shared",
        }) satisfies AccountPrivacy,
    ),
    enforcement: {} as PrivacyStatus["enforcement"],
    error: null,
    read_at: "2026-10-03T02:30:00Z",
    rows_error: null,
    rows_on_plex: [],
    snapshots_kept: 0,
    summary: "clean",
  };
}

function row(id: number, patch: Partial<Collection> = {}): Collection {
  return fullCollection({ id, slug: `row-${id}`, name: `Row ${id}`, ...patch });
}

// Every mock starts each test from here, so no test runs on what an earlier one left behind.
beforeEach(() => {
  // Left loading, so the server-wide switch above the list isn't one of the switches counted here.
  getSettings.mockReset();
  getSettings.mockReturnValue(new Promise(() => {}));
  getUsers.mockReset();
  getRequestRowSources.mockReset();
  getRequestRowSources.mockResolvedValue(sources([]));
  getPrivacyStatus.mockReset();
  getPrivacyStatus.mockResolvedValue(privacy([]));
  listCollections.mockReset();
  listCollections.mockResolvedValue([]);
  patchUser.mockReset();
  removeUser.mockReset();
  // Created with an answer, which a reset puts back.
  syncUsers.mockReset();
  setAllUsersEnabled.mockReset();
  toastSuccess.mockReset();
  toastError.mockReset();
  toastDismiss.mockReset();
});

function renderPage(client?: QueryClient) {
  return renderWithProviders(<UsersPage />, { client });
}

describe("UsersPage", () => {
  it("has the switch for new people, with nobody on the list too", async () => {
    getSettings.mockResolvedValue({ "users.auto_enable": false });
    getUsers.mockResolvedValue([]);
    renderPage();
    expect(await screen.findByRole("switch", { name: "Turn new people on automatically" })).not.toBeChecked();
  });

  it("finds people by display or Plex name and filters their current status", async () => {
    getUsers.mockResolvedValue([SARAH, { ...MIKE, display_name: "Michael", prefs: { paused: true } }]);
    renderPage();
    await screen.findByText("sarah");
    await userEvent.type(screen.getByRole("searchbox", { name: "Search users" }), "mike");
    expect(screen.getByRole("link", { name: "Michael" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "sarah" })).not.toBeInTheDocument();
    await userEvent.clear(screen.getByRole("searchbox", { name: "Search users" }));
    await userEvent.click(screen.getByRole("button", { name: /^Paused/ }));
    expect(screen.getByRole("link", { name: "Michael" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "sarah" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /^On/ }));
    expect(screen.getByRole("link", { name: "sarah" })).toBeVisible();
    expect(screen.queryByRole("link", { name: "Michael" })).not.toBeInTheDocument();
  });

  it("says nothing about a linked, shared person beyond what is ready for them", async () => {
    getUsers.mockResolvedValue([SARAH]);
    getRequestRowSources.mockResolvedValue(sources([{ user_id: SARAH.id, linked: true, ready: 3 }]));
    renderPage();
    expect(await screen.findByRole("link", { name: "3 requested titles ready" })).toHaveAttribute("href", `/users/${SARAH.id}`);
    expect(screen.queryByText("Linked")).toBeNull();
    expect(screen.queryByText("Shared", { exact: true })).toBeNull();
  });

  it("keeps select-visible and the search, filter and sort row before the roster for every screen size", async () => {
    getUsers.mockResolvedValue([SARAH, MIKE]);
    renderPage();
    await screen.findByRole("link", { name: "sarah" });
    const controls = screen.getByRole("group", { name: "User list controls" });
    await userEvent.click(within(controls).getByRole("button", { name: "Select people" }));
    const select = screen.getByRole("checkbox", { name: "Select visible users" });
    const filters = screen.getByRole("group", { name: "Filter and sort users" });
    expect(within(filters).getByRole("combobox", { name: "Sort users" })).toBeVisible();
    expect(within(filters).getByRole("searchbox", { name: "Search users" })).toBeVisible();
    expect(filters.compareDocumentPosition(screen.getByRole("table")) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(controls.compareDocumentPosition(screen.getByRole("table")) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(select.compareDocumentPosition(screen.getByRole("table")) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    await userEvent.type(screen.getByRole("searchbox", { name: "Search users" }), "sarah");
    await userEvent.click(select);
    expect(screen.getByRole("checkbox", { name: "Select sarah" })).toBeChecked();
    await userEvent.clear(screen.getByRole("searchbox", { name: "Search users" }));
    expect(screen.getByRole("checkbox", { name: "Select mike" })).not.toBeChecked();
    expect(select).toBePartiallyChecked();
  });

  it("gives every selection checkbox a 44px tap target on a coarse pointer, behind the media query only", async () => {
    getUsers.mockResolvedValue([SARAH, MIKE]);
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: "Select people" }));
    const COARSE = "[@media(pointer:coarse)]";
    for (const name of ["Select visible users", "Select sarah", "Select mike"]) {
      const box = screen.getByRole("checkbox", { name });
      // The checkbox's own label takes the taps, so a tap anywhere in the 44px box toggles it.
      const label = box.closest("label");
      expect(label, name).not.toBeNull();
      const classes = label!.className.split(" ");
      expect(classes).toContain(`${COARSE}:relative`);
      expect(classes).toContain(`${COARSE}:before:h-11`);
      expect(classes).toContain(`${COARSE}:before:min-w-11`);
      // A mouse sees the layout it always saw.
      expect(classes.filter((c) => c.startsWith("before:"))).toEqual([]);
    }
    // Clicking the label (what a tap in the enlarged area lands on) toggles the box.
    await userEvent.click(screen.getByRole("checkbox", { name: "Select sarah" }).closest("label")!);
    expect(screen.getByRole("checkbox", { name: "Select sarah" })).toBeChecked();
  });

  it("dismisses all-user actions with Escape or an outside click and keeps confirmations separate", async () => {
    getUsers.mockResolvedValue([SARAH]);
    renderPage();
    const trigger = screen.getByRole("button", { name: "All users…" });
    await userEvent.click(trigger);
    expect(screen.getByRole("dialog", { name: "All user actions" })).toBeVisible();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog", { name: "All user actions" })).not.toBeInTheDocument();
    expect(trigger).toHaveFocus();
    await userEvent.click(trigger);
    await userEvent.click(screen.getByRole("heading", { name: "Users" }));
    expect(screen.queryByRole("dialog", { name: "All user actions" })).not.toBeInTheDocument();
    await userEvent.click(trigger);
    await userEvent.click(screen.getByRole("button", { name: /^Enable all$/ }));
    expect(screen.queryByRole("dialog", { name: "All user actions" })).not.toBeInTheDocument();
    expect(screen.getByRole("dialog", { name: "Turn on every user?" })).toBeVisible();
    expect(setAllUsersEnabled).not.toHaveBeenCalled();
  });

  it("pauses only selected people without turning them off", async () => {
    getUsers.mockResolvedValue([SARAH, MIKE]);
    patchUser.mockResolvedValue(SARAH);
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: "Select people" }));
    await userEvent.click(await screen.findByRole("checkbox", { name: "Select sarah" }));
    await userEvent.click(screen.getByRole("button", { name: "Pause rebuilding" }));
    await waitFor(() => expect(patchUser).toHaveBeenCalledWith(SARAH.id, { prefs: { paused: true } }));
    expect(patchUser).toHaveBeenCalledTimes(1);
    expect(setAllUsersEnabled).not.toHaveBeenCalled();
  });

  it("keeps failed people selected after a partially saved batch", async () => {
    getUsers.mockResolvedValue([SARAH, MIKE]);
    patchUser.mockImplementation((id: number) => id === SARAH.id ? Promise.resolve(SARAH) : Promise.reject(new Error("Unavailable")));
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: "Select people" }));
    await userEvent.click(await screen.findByRole("checkbox", { name: "Select visible users" }));
    await userEvent.click(screen.getByRole("button", { name: "Pause rebuilding" }));
    expect(await screen.findByText(/1 person couldn’t be updated/)).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: "Select mike" })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Select sarah" })).not.toBeChecked();
  });

  it("shows picks watched in the last 30 days, with the last watch in the tooltip", async () => {
    const lastWatched = new Date(Date.now() - 5 * 86_400_000).toISOString();
    getUsers.mockResolvedValue([
      { ...SARAH, picks_watched_30d: 3, last_pick_watched_at: lastWatched },
    ]);

    renderPage();

    const count = await screen.findByTitle("Last watched a pick 5d ago");
    expect(count).toHaveTextContent(/^3$/);
  });

  it("shows 0 in 30 days, not a dash, when picks exist but none were watched lately", async () => {
    getUsers.mockResolvedValue([
      { ...SARAH, picks_watched_30d: 0, last_pick_watched_at: null },
    ]);

    renderPage();

    const count = await screen.findByTitle("Hasn’t watched a pick yet");
    expect(count).toHaveTextContent(/^0$/);
  });

  it("shows a dash for a person who has never had a pick", async () => {
    getUsers.mockResolvedValue([SARAH]);

    renderPage();

    expect(await screen.findByText("sarah")).toBeInTheDocument();
    expect(await screen.findByTitle("Hasn’t had a pick yet")).toHaveTextContent(/^—$/);
    expect(screen.queryByTitle(/Hasn’t watched a pick yet/)).toBeNull();
  });

  it("has no Status or Privacy column", async () => {
    getUsers.mockResolvedValue([SARAH]);

    renderPage();

    await screen.findByRole("link", { name: "sarah" });
    expect(screen.getAllByRole("columnheader").map((h) => h.textContent)).toEqual([
      "Person",
      "Titles watched",
      "Rows",
      "Picks watched30 days",
      "Last run",
      "Shortlist row on or off",
    ]);
  });

  it("tells the owner where they DO see everyone's rows — but only once they're in the list", async () => {
    getUsers.mockResolvedValue([SARAH]);
    const { unmount } = renderPage();
    // A server with no owner row yet (pre-sync) shouldn't explain a caveat nobody has hit.
    expect(await screen.findByText("sarah")).toBeInTheDocument();
    expect(screen.queryByText(/you.ll see every person.s row/i)).toBeNull();
    unmount();

    getUsers.mockResolvedValue([
      SARAH,
      { ...SARAH, id: 5, username: "steve", slug: "steve", user_type: "owner" },
    ]);
    renderPage();

    // `promotedToOwnHome` and `promotedToSharedHome` are separate Plex flags, so a friend's row
    // never reaches the owner's Home. The note used to claim otherwise and send them off to make a
    // Home user for nothing.
    expect(
      await screen.findByText(/you.ll see every person.s row/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/Collections/i)).toBeInTheDocument();
    // The note must NOT claim the owner's Home shows everyone — `promotedToOwnHome` and
    // `promotedToSharedHome` are separate flags, so a friend's row never reaches it.
    expect(screen.getByText(/Not your Home screen/i)).toBeInTheDocument();
  });

  it("only enables everyone after confirming", async () => {
    getUsers.mockResolvedValue([SARAH]);
    renderPage();

    await userEvent.click(screen.getByRole("button", { name: "All users…" }));

    await userEvent.click(
      await screen.findByRole("button", { name: /Enable all/i }),
    );
    // Nothing happens until the confirm — mirrors the "Disable all" flow.
    expect(setAllUsersEnabled).not.toHaveBeenCalled();
    expect(screen.getByText(/Turn on every user\?/i)).toBeTruthy();

    // Confirm inside the dialog.
    const dialogConfirm = screen
      .getAllByRole("button", { name: /^Enable all$/i })
      .at(-1)!;
    await userEvent.click(dialogConfirm);

    await waitFor(() => expect(setAllUsersEnabled).toHaveBeenCalledWith(true));
  });

  it("only disables everyone after confirming (it removes rows)", async () => {
    getUsers.mockResolvedValue([SARAH]);
    renderPage();

    await userEvent.click(screen.getByRole("button", { name: "All users…" }));

    await userEvent.click(
      await screen.findByRole("button", { name: /Disable all/i }),
    );
    // Nothing happens until the confirm — this wipes rows from Plex.
    expect(setAllUsersEnabled).not.toHaveBeenCalled();
    expect(screen.getByText(/Turn off every user\?/i)).toBeTruthy();

    // Confirm inside the dialog.
    const dialogConfirm = screen
      .getAllByRole("button", { name: /^Disable all$/i })
      .at(-1)!;
    await userEvent.click(dialogConfirm);

    await waitFor(() => expect(setAllUsersEnabled).toHaveBeenCalledWith(false));
  });

  it("says why when turning a user off is rejected, rather than just snapping the switch back", async () => {
    getUsers.mockResolvedValue([SARAH]);
    patchUser.mockRejectedValue(new ApiError(500, "The database is locked."));
    renderPage();

    const toggle = await screen.findByRole("switch", {
      name: /Shortlist row for sarah/i,
    });
    await userEvent.click(toggle);

    expect(await screen.findByRole("alert")).toHaveTextContent(
      /database is locked/i,
    );
    expect(patchUser).toHaveBeenCalledWith(4, { enabled: false });
    // The Switch mirrors the server, which still has her enabled.
    await waitFor(() => expect(toggle).toBeChecked());
  });

  it("re-fires the same change when the owner retries", async () => {
    getUsers.mockResolvedValue([SARAH]);
    patchUser.mockRejectedValue(new ApiError(500, "The database is locked."));
    renderPage();

    await userEvent.click(
      await screen.findByRole("switch", { name: /Shortlist row for sarah/i }),
    );
    await screen.findByRole("alert");

    patchUser.mockResolvedValue({ ...SARAH, enabled: false });
    await userEvent.click(screen.getByRole("button", { name: /Try again/i }));

    await waitFor(() => expect(patchUser).toHaveBeenCalledTimes(2));
    expect(patchUser.mock.calls.at(-1)).toEqual([4, { enabled: false }]);
  });
});

describe("UsersPage — pulling the roster again", () => {
  it("re-syncs from plex.tv on demand — the only path to it once setup is done", async () => {
    // Without this the wizard was the sole trigger, so an install that had finished setup could
    // never pick up a newly-invited user OR the owner's own row (issue #1 shipped inert).
    //
    // The whole feature lives in the cache invalidation, not the POST: assert the ROSTER refreshes.
    // Asserting only that syncUsers was called would pass just as happily with the invalidation
    // deleted, or pointed at the wrong query key.
    getUsers.mockResolvedValueOnce([SARAH]).mockResolvedValue([
      SARAH,
      {
        ...SARAH,
        id: 9,
        username: "steve",
        slug: "steve",
        user_type: "owner",
      },
    ]);
    renderPage();
    expect(await screen.findByText("sarah")).toBeInTheDocument();
    expect(screen.queryByText("steve")).toBeNull();

    await userEvent.click(
      await screen.findByRole("button", { name: /Add people/i }),
    );

    await waitFor(() => expect(syncUsers).toHaveBeenCalledTimes(1));
    expect(await screen.findByText("steve")).toBeInTheDocument();
  });

  it("says a sync is queued when a run is holding Plex, rather than looking like nothing happened", async () => {
    // Add people is a WRITER (it renames collections when a nickname drifts), so it defers to an
    // in-flight run. The page shows no counts, so without this the button would simply stop spinning
    // and the roster would be unchanged — indistinguishable from a broken button.
    getUsers.mockResolvedValue([SARAH]);
    syncUsers.mockResolvedValueOnce({
      added: 0,
      updated: 0,
      total: 0,
      queued: true,
    });
    renderPage();

    await userEvent.click(await screen.findByRole("button", { name: /Add people/ }));

    await waitFor(() =>
      expect(toastSuccess).toHaveBeenCalledWith(
        "Sync queued",
        expect.objectContaining({
          description: expect.stringContaining("the moment it finishes"),
        }),
      ),
    );
  });

  it("says plex.tv couldn’t be reached rather than silently doing nothing", async () => {
    getUsers.mockResolvedValue([SARAH]);
    syncUsers.mockRejectedValueOnce(new ApiError(502, "plex.tv timed out"));
    renderPage();

    await userEvent.click(
      await screen.findByRole("button", { name: /Add people/i }),
    );

    expect(await screen.findByRole("alert")).toHaveTextContent(/plex.tv/i);
  });
});

describe("UsersPage — account type and watch history", () => {
  it("names Managed and Owner, and says nothing for the ordinary shared account", async () => {
    getUsers.mockResolvedValue([
      SARAH,
      { ...SARAH, id: 5, username: "kid", user_type: "managed" },
      { ...SARAH, id: 9, username: "steve", user_type: "owner" },
    ]);

    renderPage();

    expect(await screen.findByText("Managed")).toBeInTheDocument();
    expect(screen.getByText("Owner")).toBeInTheDocument();
    expect(screen.queryByText("Shared")).toBeNull();
  });

  it("says Little history, and why, for a person with too little to go on", async () => {
    getUsers.mockResolvedValue([{ ...SARAH, cold_start: true, history_depth: 0 }]);

    renderPage();

    const note = await screen.findByText("Little history");
    // A requests-only person with thin history is a cold start too, and their Your requests row is
    // delivered regardless — so the tooltip must not say they get "no row at all".
    expect(note).toHaveAttribute("title", expect.stringContaining("A Your requests row is unaffected"));
    expect(note.getAttribute("title")).not.toContain("no row at all");
  });
});

describe("UsersPage — request status", () => {
  const KID: User = { ...SARAH, id: 5, username: "kid", slug: "kid", user_type: "managed" };
  const rowOf = async (name: string) => (await screen.findByRole("link", { name })).closest("tr") as HTMLElement;

  it("asks for the sources ONCE for the page, not once per person", async () => {
    getUsers.mockResolvedValue([SARAH, MIKE, KID]);
    getRequestRowSources.mockResolvedValue(sources([]));

    renderPage();

    expect(await screen.findByRole("link", { name: "sarah" })).toBeInTheDocument();
    await waitFor(() => expect(getRequestRowSources).toHaveBeenCalled());
    expect(getRequestRowSources).toHaveBeenCalledTimes(1);
    expect(getRequestRowSources).toHaveBeenCalledWith("");
  });

  it("flags only the person with no Overseerr account, and links to where it is chosen", async () => {
    getUsers.mockResolvedValue([SARAH, MIKE]);
    getRequestRowSources.mockResolvedValue(
      sources([
        { user_id: SARAH.id, linked: true, ready: 0 },
        { user_id: MIKE.id, linked: false, ready: 1 },
      ]),
    );

    renderPage();

    const none = await screen.findByRole("link", { name: "No Overseerr account linked" });
    expect(none).toHaveAttribute("href", `/users/${MIKE.id}?tab=settings`);
    expect(none.closest("tr")).toHaveTextContent("1 requested title ready");
    expect(await rowOf("sarah")).not.toHaveTextContent(/Overseerr|ready/);
  });

  it("does not tell a managed profile to sign in — it can't", async () => {
    getUsers.mockResolvedValue([KID]);
    getRequestRowSources.mockResolvedValue(sources([{ user_id: KID.id, linked: false, ready: 0 }]));

    renderPage();

    const link = await screen.findByRole("link", { name: "No local Overseerr account linked" });
    expect(link).toHaveAttribute("href", `/users/${KID.id}?tab=settings`);
    expect(link.closest("td")).not.toHaveTextContent(/sign in/i);
  });

  it("shows a person's own request tag", async () => {
    getUsers.mockResolvedValue([{ ...KID, requested_by_tag: "children" }]);
    getRequestRowSources.mockResolvedValue(sources([{ user_id: KID.id, linked: false, ready: 0 }]));

    renderPage();

    expect(await screen.findByText("Tag: children")).toBeInTheDocument();
  });

  it("says why nothing is known when the sources can't be read", async () => {
    getUsers.mockResolvedValue([SARAH]);
    getRequestRowSources.mockRejectedValue(new ApiError(502, "Bad gateway"));

    renderPage();

    // Nothing came back at all, so nothing says which source is to blame.
    expect(await screen.findByText("Couldn’t read the request sources.")).toBeVisible();
    expect(screen.queryByText(/No Overseerr account linked/)).toBeNull();
  });

  it("blames the Arrs, not Overseerr, when the failed read had only Radarr and Sonarr to talk to", async () => {
    // A refetch failed after an earlier success: the last answer still says which sources are configured.
    getUsers.mockResolvedValue([SARAH]);
    getRequestRowSources.mockRejectedValue(new ApiError(502, "Bad gateway"));
    const client = testClient();
    client.setQueryData(
      queryKeys.requestRowSources("", null),
      sources([{ user_id: SARAH.id, linked: false, ready: 0 }], {
        overseerr: "off",
        radarr: "connected",
        sonarr: "unreachable",
      }),
      { updatedAt: 0 }, // stale, so the page refetches on mount — and that refetch fails
    );

    renderPage(client);

    expect(await screen.findByText("Couldn’t read Radarr/Sonarr.")).toBeVisible();
    expect(screen.queryByText(/Couldn’t read Overseerr/)).toBeNull();
  });

  it("says Overseerr is down once, rather than that nobody has an account", async () => {
    getUsers.mockResolvedValue([SARAH, KID]);
    getRequestRowSources.mockResolvedValue(
      sources(
        [
          { user_id: SARAH.id, linked: false, ready: 0 },
          { user_id: KID.id, linked: false, ready: 0 },
        ],
        { overseerr: "unreachable" },
      ),
    );

    renderPage();

    expect(await screen.findAllByText(/Couldn’t read Overseerr/)).toHaveLength(1);
    expect(screen.queryByRole("link", { name: /Overseerr account linked/ })).toBeNull();
  });

  it("says no request source is connected once, at the top, rather than once per person", async () => {
    getUsers.mockResolvedValue([SARAH, MIKE]);
    getRequestRowSources.mockResolvedValue(
      sources([{ user_id: SARAH.id, linked: false, ready: 0 }], { overseerr: "off", radarr: "off", sonarr: "off" }),
    );

    renderPage();

    expect(await screen.findAllByText(/No request source is connected/)).toHaveLength(1);
    expect(screen.getByRole("link", { name: /Set one up in Connections/ })).toHaveAttribute("href", "/settings/connections");
    expect(screen.queryByRole("link", { name: /Overseerr account linked/ })).toBeNull();
  });

  it("does not blame the person for a missing account when only Radarr/Sonarr are connected", async () => {
    getUsers.mockResolvedValue([{ ...SARAH, requested_by_tag: "sarah-asked" }, MIKE]);
    getRequestRowSources.mockResolvedValue(
      sources([{ user_id: SARAH.id, linked: false, ready: 3 }], { overseerr: "off", radarr: "connected" }),
    );

    renderPage();

    const tag = await screen.findByText("Tag: sarah-asked");
    expect(tag.closest("td")).toHaveTextContent("3 requested titles ready");
    expect(screen.queryByRole("link", { name: /Overseerr account linked/ })).toBeNull();
    expect(await rowOf("mike")).not.toHaveTextContent(/ready|Overseerr/);
  });

  it("says the sources are still being read", async () => {
    getUsers.mockResolvedValue([SARAH]);
    getRequestRowSources.mockReturnValue(new Promise(() => {}));

    renderPage();

    expect(await screen.findByText("Checking request sources…")).toBeVisible();
    expect(screen.queryByRole("link", { name: /Overseerr account linked/ })).toBeNull();
  });
});

describe("UsersPage — Plex Home accounts", () => {
  /** plex.tv reports `restricted: true` for EVERY Plex Home managed account — with a parental preset
   *  or without. Only `restriction_profile` says which, and the two must not look the same. */
  const managed = (restriction_profile: string): User => ({
    ...SARAH,
    id: 9,
    username: "kid",
    slug: "kid",
    user_type: "managed",
    restricted: true,
    restriction_profile,
    enabled: false,
  });

  it("excludes Plex-restricted accounts from Active even when enabled is stored", async () => {
    const ui = userEvent.setup();
    getUsers.mockResolvedValue([SARAH, { ...managed("Younger Kid"), enabled: true }]);
    renderPage();
    await screen.findByRole("link", { name: "kid" });
    await ui.click(screen.getByRole("button", { name: /^On/ }));
    expect(screen.getByRole("link", { name: "sarah" })).toBeVisible();
    expect(screen.queryByRole("link", { name: "kid" })).not.toBeInTheDocument();
    await ui.click(screen.getByRole("button", { name: /^Needs attention/ }));
    expect(screen.getByRole("link", { name: "kid" })).toBeVisible();
  });

  it("says an account LEFT rather than just showing it switched off", async () => {
    // `enabled: false` means two unrelated things — the owner turned them off, or Plex no longer has
    // them. Rendered identically, a departed account is an unexplained row with no action attached.
    getUsers.mockResolvedValue([
      { ...SARAH, enabled: false, departed: true },
      { ...MIKE, enabled: false, departed: false },
    ]);
    renderPage();

    expect(await screen.findByText(/left the server/i)).toBeInTheDocument();
    // Exactly one — the manually-disabled account must not be labelled as gone.
    expect(screen.getAllByText(/left the server/i)).toHaveLength(1);
  });

  it("offers Remove only for someone who actually left", async () => {
    // On an active account this control would read as "delete this user", dropping their whole
    // history while the nightly run keeps rebuilding their row.
    getUsers.mockResolvedValue([
      { ...SARAH, enabled: false, departed: true },
      { ...MIKE, enabled: true, departed: false },
    ]);
    renderPage();

    await screen.findByText(/left the server/i);
    expect(screen.getAllByRole("button", { name: /remove/i })).toHaveLength(1);
  });

  it("will not switch a departed person back on, and says why", async () => {
    getUsers.mockResolvedValue([{ ...SARAH, enabled: false, departed: true }]);
    renderPage();

    const toggle = await screen.findByRole("switch", { name: /shortlist row for/i });
    expect(toggle).toHaveAttribute("aria-disabled", "true");
    expect(toggle).toHaveAccessibleDescription("No longer on this Plex server");
  });

  it("removes the person and says what it dropped", async () => {
    getUsers.mockResolvedValue([{ ...SARAH, enabled: false, departed: true }]);
    removeUser.mockResolvedValue({
      user_id: SARAH.id,
      picks_deleted: 60,
      runs_deleted: 4,
    });
    renderPage();

    await userEvent.click(
      await screen.findByRole("button", { name: /remove/i }),
    );
    const dialog = await screen.findByRole("dialog", { name: "Remove sarah?" });
    expect(dialog).toHaveTextContent("Deletes their pick and run history");
    await userEvent.click(within(dialog).getByRole("button", { name: /^remove$/i }));

    await waitFor(() => expect(removeUser).toHaveBeenCalledWith(SARAH.id));
    await waitFor(() => expect(toastSuccess).toHaveBeenCalledWith("sarah removed. 60 picks and 4 runs deleted."));
  });

  it("flags an account that can see other people's rows", async () => {
    // The Users list is where an owner scans, so the one account with a live privacy exposure has to
    // be distinguishable HERE — not only after clicking into it. Plex refuses a share filter for a
    // profiled account, so nothing Shortlist does can hide those rows; saying so is all it can do.
    getUsers.mockResolvedValue([managed("older_kid")]);
    getPrivacyStatus.mockResolvedValue({
      ...privacy([{ user_id: 9, state: "refused_by_plex", missing: ["shortlist_sarah", "shortlist_mike", "shortlist_jess"] }]),
      enforcement: sawRows(),
    });
    renderPage();

    expect(await screen.findByText(/sees 3 rows not theirs/i)).toBeInTheDocument();
  });

  it("does not flag a profiled account that sees nothing", async () => {
    // `little_kid` genuinely sees no collections: a run looked through its eyes and saw none. A badge
    // on every profiled account would train the owner to ignore the one that matters.
    getUsers.mockResolvedValue([managed("little_kid")]);
    getPrivacyStatus.mockResolvedValue({
      ...privacy([{ user_id: 9, state: "refused_by_plex", missing: ["shortlist_sarah", "shortlist_mike"] }]),
      enforcement: { unhideable_measured: true, unhideable: {}, unchecked: [] } as unknown as PrivacyStatus["enforcement"],
    });
    renderPage();

    await screen.findByText(/^No row: Younger Kid restriction profile/);
    expect(await screen.findByText(/Won’t accept share filters/)).toBeInTheDocument();
    expect(screen.queryByText(/sees \d+ rows? not theirs/i)).toBeNull();
    expect(screen.queryByRole("link", { name: /rows? that (isn|aren).t theirs/ })).toBeNull();
  });

  it("names the actual restriction profile rather than a bare 'Restricted'", async () => {
    // "Younger Kid" tells the owner what they set and therefore what to change; "Restricted" does not.
    getUsers.mockResolvedValue([managed("little_kid")]);
    renderPage();

    expect(await screen.findByText(/^No row: Younger Kid restriction profile/)).toBeInTheDocument();
  });

  it("gates the toggle only for an account Plex really hides everything from", async () => {
    getUsers.mockResolvedValue([managed("little_kid")]);
    renderPage();

    await screen.findByText(/^No row: Younger Kid restriction profile/);
    const toggle = screen.getByRole("switch");
    // NOT the native `disabled` attribute. It drops the control out of the tab order and takes its
    // explanation with it, which is how this shipped saying nothing at all to a keyboard or a
    // screen reader — the reason was in a `title`, reachable only by hovering a mouse over it.
    expect(toggle).not.toBeDisabled();
    expect(toggle).toHaveAttribute("aria-disabled", "true");
  });

  it("says WHY that toggle is gated, in text assistive tech can reach", async () => {
    getUsers.mockResolvedValue([managed("little_kid")]);
    renderPage();

    await screen.findByText(/^No row: Younger Kid restriction profile/);
    const reasonId =
      screen.getByRole("switch").getAttribute("aria-describedby") ?? "";
    expect(reasonId).not.toBe("");
    expect(document.getElementById(reasonId)?.textContent).toMatch(
      /Younger Kid restriction profile.*Settings → Users & Sharing/s,
    );
  });

  it("ignores a click on the gated toggle instead of sending a patch Plex would defeat", async () => {
    // `aria-disabled` is advisory: Radix still fires the change event, so the guard has to be real.
    getUsers.mockResolvedValue([managed("little_kid")]);
    renderPage();

    await screen.findByText(/^No row: Younger Kid restriction profile/);
    await userEvent.click(screen.getByRole("switch"));

    expect(patchUser).not.toHaveBeenCalled();
  });

  it("treats a managed account with NO profile as an ordinary user", async () => {
    // Issue #20: keying on `restricted` badged these as parental-controlled and greyed out their
    // toggle, when Plex hides nothing from them and they need a row (and privacy filters) like anyone.
    getUsers.mockResolvedValue([managed("")]);
    renderPage();

    await screen.findByText("kid");
    expect(screen.getByRole("switch")).toBeEnabled();
    expect(screen.queryByText(/Younger Kid|Older Kid|Teen/)).toBeNull();
  });

  it("can be enabled, which the old gate made impossible", async () => {
    getUsers.mockResolvedValue([managed("")]);
    patchUser.mockResolvedValue({});
    renderPage();

    await screen.findByText("kid");
    await userEvent.click(screen.getByRole("switch"));

    expect(patchUser).toHaveBeenCalledWith(9, { enabled: true });
  });
});

/** The way back to the watching-account tool.
 *
 *  It used to live only on the owner note, which is dismissible — and dismissing "you see everyone's
 *  rows" is how people say "yes, I know", not "hide the tool from me for ever". Once dismissed, the
 *  only route back was remembering the URL.
 */
describe("UsersPage — reaching the watching account", () => {
  it("offers it in the header when an owner is registered", async () => {
    getUsers.mockResolvedValue([
      { ...SARAH, id: 1, username: "owner", slug: "owner", user_type: "owner" },
      SARAH,
    ]);

    renderPage();

    const link = await screen.findByRole("link", {
      name: /watching account/i,
    });
    // Deep-links past the explainer to the tool itself.
    expect(link).toHaveAttribute("href", "/watching-account?setup=1");
  });

  it("does not offer it when there is no owner row to act on", async () => {
    // The stock roster is shared users only — nobody here HAS the owner's problem.
    getUsers.mockResolvedValue([SARAH, MIKE]);

    renderPage();

    await screen.findByText(/sarah/i);
    expect(
      screen.queryByRole("link", { name: /watching account/i }),
    ).not.toBeInTheDocument();
  });
});

/** The Users card (design refresh, app-users): one state vocabulary, a Privacy column read from the
 *  same live reading as the Privacy page, a Rows column, and bulk actions behind a selection mode. */
describe("UsersPage — one state vocabulary and the privacy column", () => {
  const KID: User = {
    ...SARAH,
    id: 9,
    username: "kid",
    slug: "kid",
    user_type: "managed",
    restricted: true,
    restriction_profile: "older_kid",
    enabled: true,
  };

  it("says Paused in words, and leaves On and Off to the switch", async () => {
    getUsers.mockResolvedValue([
      SARAH,
      { ...MIKE, prefs: { paused: true } },
      { ...SARAH, id: 6, username: "jess", slug: "jess", enabled: false },
    ]);
    renderPage();

    const rowOf = async (name: string) => (await screen.findByRole("link", { name })).closest("tr") as HTMLElement;
    expect(within(await rowOf("mike")).getByTestId("user-state")).toHaveTextContent(/^Paused$/);
    for (const name of ["sarah", "jess"]) expect(within(await rowOf(name)).queryByTestId("user-state")).toBeNull();
    expect(within(await rowOf("jess")).getByRole("switch")).not.toBeChecked();
  });

  it("says a restriction profile is why there is no row, never in red", async () => {
    getUsers.mockResolvedValue([KID]);
    renderPage();

    const note = await screen.findByTestId("restricted-pill");
    expect(note).toHaveTextContent("No row: Older Kid restriction profile");
    expect(note.className).not.toMatch(/destructive/);
    expect(within(note.closest("tr") as HTMLElement).getByRole("switch")).not.toBeChecked();
  });

  it("filters by All, Needs attention, On, Paused and Off, with counts", async () => {
    getUsers.mockResolvedValue([SARAH, { ...MIKE, prefs: { paused: true } }, KID]);
    renderPage();
    await screen.findByRole("link", { name: "sarah" });

    const filters = screen.getByRole("group", { name: "Show" });
    expect(within(filters).getAllByRole("button").map((b) => b.textContent)).toEqual([
      "All3",
      "Needs attention1",
      "On1",
      "Paused1",
      "Off1",
    ]);

    await userEvent.click(within(filters).getByRole("button", { name: /^Off/ }));
    expect(screen.getByRole("link", { name: "kid" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "sarah" })).toBeNull();
  });

  it("puts how many rows a person can see in words, with the way to fix it", async () => {
    getUsers.mockResolvedValue([KID]);
    getPrivacyStatus.mockResolvedValue({
      ...privacy([{ user_id: KID.id, state: "refused_by_plex", missing: ["shortlist_sarah", "shortlist_mike", "shortlist_jess"] }]),
      enforcement: sawRows(),
    });
    renderPage();

    const link = await screen.findByRole("link", { name: /kid can see 3 rows that aren’t theirs/ });
    expect(link).toHaveTextContent("How to fix in Plex");
    expect(link).toHaveAttribute("href", `/users/${KID.id}`);
    expect(link.parentElement).toHaveTextContent("Sees 3 rows not theirs, How to fix in Plex");
    expect(link.parentElement!.className).toMatch(/text-warning/);
  });

  it("counts rows the way the Dashboard and Privacy do, not the run's per-library collections", async () => {
    getUsers.mockResolvedValue([{ ...KID, unhidden_rows: 5 }]);
    getPrivacyStatus.mockResolvedValue({
      ...privacy([{ user_id: KID.id, state: "refused_by_plex", missing: ["shortlist_sarah", "shortlist_mike", "shortlist_jess"] }]),
      enforcement: sawRows(),
    });
    renderPage();

    const kidRow = (await screen.findByRole("link", { name: "kid" })).closest("tr") as HTMLElement;
    expect(await within(kidRow).findByText(/Sees 3 rows not theirs/)).toBeInTheDocument();
    expect(within(kidRow).queryByText(/5 rows/)).toBeNull();
  });

  it("counts the rows each person is in, and none for someone who is off", async () => {
    getUsers.mockResolvedValue([SARAH, { ...MIKE, enabled: false }]);
    listCollections.mockResolvedValue([
      row(1),
      row(2, { audience: "subset", audience_user_ids: [SARAH.id] }),
      row(3, { audience: "subset", audience_user_ids: [MIKE.id] }),
      row(4, { enabled: false }),
    ]);
    renderPage();

    const sarahRow = (await screen.findByRole("link", { name: "sarah" })).closest("tr") as HTMLElement;
    await waitFor(() => expect(within(sarahRow).getByTestId("user-rows")).toHaveTextContent(/^2$/));
    const mikeRow = screen.getByRole("link", { name: "mike" }).closest("tr") as HTMLElement;
    expect(within(mikeRow).getByTestId("user-rows")).toHaveTextContent(/^—$/);
  });

  it("keeps the bulk controls out of the way until you choose to select people", async () => {
    getUsers.mockResolvedValue([SARAH, MIKE]);
    renderPage();
    await screen.findByRole("link", { name: "sarah" });

    expect(screen.queryByRole("checkbox", { name: "Select sarah" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Select people" }));
    expect(screen.getByRole("checkbox", { name: "Select sarah" })).toBeInTheDocument();

    // Nobody is ticked yet, so there is nobody to pause.
    expect(screen.getByRole("button", { name: "Pause rebuilding" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Resume rebuilding" })).toBeDisabled();
    await userEvent.click(screen.getByRole("checkbox", { name: "Select sarah" }));
    expect(screen.getByRole("button", { name: "Pause rebuilding" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Resume rebuilding" })).toBeEnabled();

    await userEvent.click(screen.getByRole("button", { name: "Done selecting" }));
    expect(screen.queryByRole("checkbox", { name: "Select sarah" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Pause rebuilding" })).toBeNull();
  });

  it("says what pausing really does: rows come off Home, nothing is deleted", async () => {
    // users.py: pausing queues `user.pause.hide`, which demotes the rows off every surface at once —
    // the collections stay. "Rows stay on Plex exactly as they are" would be wrong.
    getUsers.mockResolvedValue([{ ...SARAH, prefs: { paused: true } }]);
    renderPage();

    expect(await screen.findByTestId("user-state")).toHaveAttribute(
      "title",
      expect.stringMatching(/off Home and Recommended/),
    );
  });
});

describe("UsersPage — two changes at once, and failures", () => {
  const toggle = (name: string) => screen.findByRole("switch", { name: `Shortlist row for ${name}` });

  /** Both PATCHes stay in flight until the test settles them. */
  function holdPatches() {
    const settle = new Map<number, { resolve: () => void; reject: (error: unknown) => void }>();
    patchUser.mockImplementation(
      (id: number) =>
        new Promise((resolve, reject) => {
          settle.set(id, { resolve: () => resolve(SARAH), reject });
        }),
    );
    return settle;
  }

  it("still reports both toggles when the second is pressed before the first settles", async () => {
    getUsers.mockResolvedValue([SARAH, MIKE]);
    const settle = holdPatches();
    renderPage();

    await userEvent.click(await toggle("sarah"));
    await userEvent.click(await toggle("mike"));
    await waitFor(() => expect(settle.size).toBe(2));
    settle.get(MIKE.id)?.resolve();
    settle.get(SARAH.id)?.reject(new ApiError(500, "The database is locked."));

    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn’t turn off sarah. The database is locked.");
    expect(toastDismiss).toHaveBeenCalledWith(`user-toggle-${SARAH.id}`);
    await waitFor(() =>
      expect(toastSuccess).toHaveBeenCalledWith("mike is off", expect.objectContaining({ id: `user-toggle-${MIKE.id}` })),
    );
    expect(toastError).not.toHaveBeenCalled();
  });

  it("does not say rows are off Plex while their removal is still queued", async () => {
    getUsers.mockResolvedValue([SARAH]);
    patchUser.mockResolvedValue({ ...SARAH, enabled: false, queued: true });
    renderPage();

    await userEvent.click(await toggle("sarah"));

    await waitFor(() =>
      expect(toastSuccess).toHaveBeenCalledWith(
        "sarah is off",
        expect.objectContaining({
          description: "Their rows come off Plex when Shortlist can write to Plex, for example after the current run.",
        }),
      ),
    );
  });

  it("reports a failure in the toast when the page was left before the answer came", async () => {
    getUsers.mockResolvedValue([SARAH]);
    const settle = holdPatches();
    const page = renderPage();

    await userEvent.click(await toggle("sarah"));
    await waitFor(() => expect(settle.size).toBe(1));
    page.unmount();
    settle.get(SARAH.id)?.reject(new ApiError(500, "The database is locked."));

    await waitFor(() =>
      expect(toastError).toHaveBeenCalledWith("Couldn’t turn off sarah", {
        id: `user-toggle-${SARAH.id}`,
        description: "The database is locked.",
      }),
    );
  });

  it("reports a failed bulk pause once", async () => {
    getUsers.mockResolvedValue([SARAH]);
    patchUser.mockRejectedValue(new ApiError(500, "The database is locked."));
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: "Select people" }));
    await userEvent.click(await screen.findByRole("checkbox", { name: "Select sarah" }));
    await userEvent.click(screen.getByRole("button", { name: "Pause rebuilding" }));

    expect(await screen.findByText(/1 person couldn’t be updated/)).toBeInTheDocument();
    expect(screen.getAllByRole("alert")).toHaveLength(1);
  });

  it("shows a failed Disable all inside its dialog, and not again on the next open", async () => {
    getUsers.mockResolvedValue([SARAH]);
    setAllUsersEnabled.mockRejectedValueOnce(new ApiError(500, "The database is locked."));
    renderPage();
    const openDialog = async () => {
      await userEvent.click(screen.getByRole("button", { name: "All users…" }));
      await userEvent.click(await screen.findByRole("button", { name: "Disable all" }));
      return screen.getByRole("dialog", { name: "Turn off every user?" });
    };

    const dialog = await openDialog();
    await userEvent.click(within(dialog).getByRole("button", { name: "Disable all" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("The database is locked.");
    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));

    expect(within(await openDialog()).queryByRole("alert")).not.toBeInTheDocument();
  });

  it("leaves the switch usable for a profiled account Plex does not restrict", async () => {
    getUsers.mockResolvedValue([{ ...SARAH, restricted: false, restriction_profile: "little_kid" }]);
    renderPage();

    const control = await toggle("sarah");
    expect(control).toBeChecked();
    expect(control).not.toHaveAttribute("aria-disabled", "true");
    expect(screen.getByTestId("restricted-pill")).not.toHaveAttribute("title");
  });

  it("names the switch by the name on screen, and counts one in the singular", async () => {
    getUsers.mockResolvedValue([{ ...SARAH, display_name: "Sally", history_depth: 1 }]);
    renderPage();

    expect(await toggle("Sally")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Sally" }).closest("tr")!.querySelectorAll("td")[1]).toHaveTextContent(/^1$/);
    expect(screen.getByText("Showing 1 of 1 person")).toBeInTheDocument();
  });
});

describe("UsersPage — what the live privacy reading says about an account", () => {
  /** A run looked through mike and Plex showed him rows his stored filter excludes. */
  const notApplied = (): PrivacyStatus => {
    const status = privacy([{ user_id: MIKE.id, state: "hiding" }]);
    return {
      ...status,
      accounts: status.accounts.map((a) => ({ ...a, user: "mike", slug: "mike", hides: ["shortlist_sarah"] })),
      rows_on_plex: ["shortlist_sarah"],
      enforcement: { measured: true, not_enforced: { mike: ["1"] } } as unknown as PrivacyStatus["enforcement"],
    };
  };

  it("never says an account is hiding every row when Plex was seen not applying the rules", async () => {
    getUsers.mockResolvedValue([MIKE]);
    getPrivacyStatus.mockResolvedValue(notApplied());
    renderPage();

    expect(await screen.findByText(/1 rule stored, not applied/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^Needs attention/ })).toHaveTextContent("Needs attention1");
  });

  it("lists an account with missing share filters under Needs attention", async () => {
    getUsers.mockResolvedValue([SARAH, MIKE]);
    getPrivacyStatus.mockResolvedValue(privacy([{ user_id: MIKE.id, state: "missing", missing: ["shortlist_sarah"] }]));
    renderPage();
    expect(await screen.findByText(/Missing share filters/)).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: /^Needs attention/ }));

    expect(screen.getByRole("link", { name: "mike" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "sarah" })).not.toBeInTheDocument();
  });
});

describe("UsersPage — a person is only silent when every other row is hidden from them", () => {
  const rows = ["shortlist_mike"];
  /** sarah's account as plex.tv reports it, clean unless patched. */
  const reading = (account: Partial<AccountPrivacy> = {}, status: Partial<PrivacyStatus> = {}): PrivacyStatus => {
    const base = privacy([{ user_id: SARAH.id, state: "hiding" }]);
    return {
      ...base,
      rows_on_plex: rows,
      accounts: base.accounts.map((a) => ({ ...a, user: "sarah", slug: "sarah", hides: rows, ...account })),
      ...status,
    };
  };
  const personCell = async (status: PrivacyStatus) => {
    getUsers.mockResolvedValue([SARAH]);
    getPrivacyStatus.mockResolvedValue(status);
    getRequestRowSources.mockResolvedValue(sources([{ user_id: SARAH.id, linked: true, ready: 0 }]));
    renderPage();
    const cell = (await screen.findByRole("link", { name: "sarah" })).closest("td") as HTMLElement;
    await waitFor(() => expect(screen.queryByText("Checking who can see whose row…")).toBeNull());
    return cell;
  };

  it("says nothing for the exact clean account", async () => {
    const cell = await personCell(reading());
    expect(cell).toHaveTextContent(/^SAsarah$/);
  });

  it.each([
    ["a row nobody checked", { hides: [] }, /1 row not checked/],
    ["an account not checked", { state: "unknown" }, /Not checked/],
    ["a missing share filter", { state: "missing", hides: [], missing: rows }, /Missing share filters/],
    ["a filter Plex can't read", { state: "unreadable_filter", hides: [], missing: rows }, /can’t read its share filter/],
    ["a refused account", { state: "refused_by_plex", hides: [], missing: rows }, /Nobody could check/],
    ["sharing left alone", { state: "left_alone", hides: [] }, /Left alone/],
    ["the owner", { state: "owner", hides: [] }, /Sees every row/],
  ] as const)("says %s in words", async (_name, patch, words) => {
    const cell = await personCell(reading(patch as unknown as Partial<AccountPrivacy>));
    expect(cell).toHaveTextContent(words);
  });

  it("says a person plex.tv lists no share for is not checked", async () => {
    const cell = await personCell(reading({}, { accounts: [] }));
    expect(cell).toHaveTextContent("No share on plex.tv, so privacy isn’t checked");
  });

  it("says sharing left alone once", async () => {
    getUsers.mockResolvedValue([{ ...SARAH, manage_sharing: false }]);
    getPrivacyStatus.mockResolvedValue(reading({ state: "left_alone", hides: [] }));
    renderPage();
    expect(await screen.findByText("Sharing untouched")).toBeVisible();
    await waitFor(() => expect(screen.queryByText("Checking who can see whose row…")).toBeNull());
    expect(screen.queryByText(/Left alone/)).toBeNull();
  });

  it("says the reading is loading", async () => {
    getUsers.mockResolvedValue([SARAH]);
    getPrivacyStatus.mockReturnValue(new Promise(() => {}));
    renderPage();
    expect(await screen.findByText("Checking who can see whose row…")).toBeVisible();
  });

  it("says both reads are loading on one line, outside the flow of the list", async () => {
    getUsers.mockResolvedValue([SARAH]);
    getPrivacyStatus.mockReturnValue(new Promise(() => {}));
    getRequestRowSources.mockReturnValue(new Promise(() => {}));
    renderPage();
    const line = await screen.findByText("Checking who can see whose row and request sources…");
    expect(line).toHaveClass("absolute");
  });

  it("says the reading failed, keeps the last run's finding, and reads again on request", async () => {
    getUsers.mockResolvedValue([{ ...SARAH, unhidden_rows: 2 }]);
    getPrivacyStatus.mockRejectedValue(new ApiError(502, "plex.tv timed out"));
    renderPage();
    expect(await screen.findByText(/can’t say who can see whose row. plex.tv timed out/)).toBeVisible();
    expect(screen.getByText(/The last run found they could see other people’s rows/)).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(getPrivacyStatus).toHaveBeenCalledTimes(2));
  });

  it.each([
    ["plex.tv failed", { error: "timed out", accounts: [] }, /can’t say who can see whose row. timed out/],
    ["the rows read failed", { rows_error: "PMS down", rows_on_plex: [] }, /privacy can’t be checked. PMS down/],
    ["the verdict is unknown", { summary: "some_future_state" }, /Unrecognised privacy status/],
  ])("says so above the list when %s", async (_name, patch, words) => {
    await personCell(reading({}, patch));
    expect(screen.getByText(words)).toBeVisible();
  });

  it.each([
    ["plex.tv failed", { error: "timed out", accounts: [] }],
    ["the rows read failed", { rows_error: "PMS down", rows_on_plex: [] }],
  ])("keeps the last run's finding on the person's line when %s", async (_name, patch) => {
    getUsers.mockResolvedValue([{ ...SARAH, unhidden_rows: 2 }]);
    getPrivacyStatus.mockResolvedValue(reading({}, patch));
    renderPage();
    expect(await screen.findByText("The last run found they could see other people’s rows")).toBeVisible();
  });

  it("reads an account state it doesn't know as not checked", async () => {
    const cell = await personCell(reading({ state: "from_a_newer_server" as AccountPrivacy["state"] }));
    expect(cell).toHaveTextContent("Not checked, See Privacy");
  });

  it("says an account Shortlist has not synced has no answer yet", async () => {
    const base = reading();
    const unsynced = { ...base.accounts[0]!, account_id: 9999, user_id: null, user: "jess", slug: "jess" };
    await personCell({ ...base, accounts: [...base.accounts, unsynced] });
    expect(screen.getByText(/1 Plex account isn’t synced yet, so its privacy isn’t known/)).toBeVisible();
  });
});
