import { screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { queryKeys } from "@/lib/queries";
import { UserDetailBody } from "@/pages/user-detail";
import type * as ApiModule from "@/lib/api";
import type { AccountPrivacy, PrivacyStatus, User, UserRow } from "@/lib/types";
import { renderWithProviders } from "@/test/support/render-app";
import { accountPrivacy, privacyReading, userPick, userRow } from "@/test/support/user-detail-fixtures";
import { makeUser } from "@/test/support/user-fixtures";

const { userRows, privacyStatus } = vi.hoisted(() => ({
  userRows: { current: [] as UserRow[] },
  privacyStatus: { current: null as PrivacyStatus | null },
}));
vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  // Imported here: a mock factory runs before this file's own imports are bound.
  const { userDetailApi } = await import("@/test/support/user-detail-fixtures");
  return {
    ...actual,
    api: userDetailApi({
      getUserRows: () => userRows.current,
      getPrivacyStatus: () => privacyStatus.current!,
    }),
  };
});

const KID = makeUser({
  id: 2,
  username: "kid",
  slug: "kid",
  user_type: "managed",
  enabled: false,
  restricted: true,
  restriction_profile: "older_kid",
  unhidden_rows: 5,
});

function renderBody(user: User) {
  return renderWithProviders(<UserDetailBody user={user} />);
}

const kidReading = (state: AccountPrivacy["state"], missing: string[]) =>
  privacyReading({ accounts: [accountPrivacy({ user_id: 2, user: "kid", state, missing })] });

beforeEach(() => {
  userRows.current = [
    userRow({ collection_id: 1, name: "Picked for You", recent_count: 8, picks: [userPick(1)] }),
  ];
  privacyStatus.current = kidReading("refused_by_plex", ["a", "b", "c"]);
});

describe("an Off person's page", () => {
  it("is plainly Off: Run now disabled with a reason, no Active switch, rows not applying", async () => {
    renderBody(KID);

    expect(screen.getByRole("button", { name: /Run for kid/ })).toBeDisabled();
    expect(screen.getByText(/Clear kid’s Restriction Profile in Plex first/)).toBeInTheDocument();
    expect(screen.queryByRole("switch", { name: "Active" })).toBeNull();
    expect(await screen.findByRole("switch", { name: /does not apply while kid is off/ })).toBeDisabled();
  });

  it("offers the fix in Plex, not a Turn on that could not change anything, when a profile keeps them off", () => {
    renderBody(KID);

    expect(screen.queryByRole("button", { name: "Turn on" })).toBeNull();
    expect(screen.getByRole("link", { name: /Fix in Plex/ })).toHaveAttribute(
      "href",
      expect.stringContaining("app.plex.tv"),
    );
  });

  it("badges the profile as a neutral outline, not a red alarm", () => {
    renderBody(KID);

    const badge = screen.getByText("Restriction: Older Kid");
    expect(badge.className).not.toMatch(/bg-destructive/);
    expect(badge.className).toMatch(/border/);
  });

  it("leads the title with a Users breadcrumb instead of a back line above it", () => {
    renderBody(KID);

    // The separator is spoken: a screen reader hears "Users / kid", not "Userskid".
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Users / kid");
    expect(screen.getByRole("link", { name: "Users" })).toHaveAttribute("href", "/users");
  });

  it("names unbuilt rows in plain words, never with raw tokens or token chips", async () => {
    userRows.current = [
      userRow({ collection_id: 2, slug: "because", name: "🎯 Because you watched {top_seed}", media: "movie", is_default: false }),
      userRow({ collection_id: 3, slug: "seen", name: "☕ {library_name} you've already seen", is_default: false }),
    ];
    renderBody(KID);

    expect(await screen.findByText("🎯 Because you watched …")).toBeInTheDocument();
    expect(screen.getByText("☕ You've already seen")).toBeInTheDocument();
    expect(document.body.textContent).not.toContain("{");
  });

  it("counts rows, not collections, and gives the Plex fix once", async () => {
    renderBody(KID);

    const banner = await screen.findByTestId("off-banner");
    expect(await screen.findByText(/kid can see 3 rows that aren’t theirs/)).toBeInTheDocument();
    expect(banner).not.toHaveTextContent(/collection/i);
    expect(banner).not.toHaveTextContent(/5 /);
    expect(banner).toHaveTextContent("Restriction Profile → None");
  });

  it("names the person in a row titled with {user}", async () => {
    userRows.current = [userRow({ collection_id: 4, slug: "mine", name: "{user}'s picks", is_default: false })];
    const rows = { ...KID.called.rows, name: "Kiddo" };
    renderBody({ ...KID, called: { ...KID.called, rows } });

    expect(await screen.findByText("Kiddo's picks")).toBeInTheDocument();
  });

  it.each([
    ["while they are switched off", KID],
    ["for a profile added after a row existed", { ...KID, enabled: true }],
  ])("still lists the picks of a row that is on Plex, and says no NEW rows are built, %s", async (_when, user) => {
    renderBody(user);

    expect(await screen.findByText("Title 1")).toBeInTheDocument();
    expect(await screen.findByTestId("off-banner")).toHaveTextContent(/No new rows are built for kid/);
  });

  it("says turning them off does not fix an exposure", async () => {
    renderBody(KID);

    const banner = await screen.findByTestId("off-banner");
    await vi.waitFor(() => expect(banner).toHaveTextContent(/Turning kid off in Shortlist does not fix this/));
  });

  describe("when the live reading is unavailable", () => {
    it("falls back to the last run's collection count, labelled as such, when plex.tv failed", async () => {
      privacyStatus.current = privacyReading({ error: "plex.tv timed out" });
      renderBody(KID);

      const banner = await screen.findByTestId("off-banner");
      await vi.waitFor(() => expect(banner).toHaveTextContent(/last run/i));
      expect(banner).toHaveTextContent(/5 collections/);
    });

    it("falls back when the account is not in the reading", async () => {
      privacyStatus.current = privacyReading();
      renderBody(KID);

      const banner = await screen.findByTestId("off-banner");
      await vi.waitFor(() => expect(banner).toHaveTextContent(/5 collections/));
    });

    it("says it could not check when there is no run count either", async () => {
      privacyStatus.current = privacyReading({ error: "plex.tv timed out" });
      renderBody({ ...KID, unhidden_rows: 0 });

      const banner = await screen.findByTestId("off-banner");
      await vi.waitFor(() => expect(banner).toHaveTextContent(/couldn.t check what kid can see/i));
    });
  });

  it("is not Off for a profile on an account not reported restricted", () => {
    renderBody({ ...KID, enabled: true, restricted: false });

    expect(screen.queryByTestId("off-banner")).toBeNull();
    expect(screen.getByRole("switch", { name: "Active" })).toBeChecked();
  });

  it("walks through the Plex fix for a profiled account that is exposed but not Off", async () => {
    renderBody({ ...KID, enabled: true, restricted: false });

    const banner = await screen.findByTestId("profile-exposure-banner");
    expect(await screen.findByText(/kid can see 3 rows that aren’t theirs/)).toBeInTheDocument();
    expect(banner).toHaveTextContent("Restriction Profile → None");
    expect(banner).not.toHaveTextContent(/\bOff\b/);
    expect(banner).not.toHaveTextContent(/does not fix this/);
    expect(screen.getByRole("link", { name: /Open Plex Users/ })).toBeInTheDocument();
  });

  it("shows no profile banner on a profiled account nothing is exposed on", async () => {
    privacyStatus.current = kidReading("hiding", []);
    const { client } = renderBody({ ...KID, enabled: true, restricted: false, unhidden_rows: 0 });

    await screen.findByText("Title 1");
    // The banner also draws nothing while the privacy reading is pending, so wait for the reading itself.
    await waitFor(() => expect(client.getQueryState(queryKeys.privacyStatus)?.status).toBe("success"));
    expect(screen.queryByTestId("profile-exposure-banner")).toBeNull();
  });

  it("offers Turn on to a person who is merely switched off", () => {
    renderBody({ ...KID, restricted: false, restriction_profile: "" });

    expect(screen.getByRole("button", { name: "Turn on" })).toBeInTheDocument();
    expect(screen.queryByText("Turn kid on first")).toBeNull();
  });
});

describe("an active person's page", () => {
  it("shows an Active switch and an enabled Run now", () => {
    renderBody({ ...KID, enabled: true, restriction_profile: "" });

    expect(screen.getByRole("switch", { name: "Active" })).toBeChecked();
    expect(screen.getByRole("button", { name: /Run for kid/ })).toBeEnabled();
    expect(screen.queryByTestId("off-banner")).toBeNull();
  });
});
