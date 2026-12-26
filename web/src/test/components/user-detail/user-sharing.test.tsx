import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { UserSharing } from "@/components/user-detail/user-sharing";
import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import type { User, UserPatch } from "@/lib/types";
import { renderWithProviders } from "@/test/support/render-app";
import { makeUser } from "@/test/support/user-fixtures";

const patchUser = vi.hoisted(() => vi.fn<(id: number, patch: UserPatch) => Promise<unknown>>());

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return { ...actual, api: { patchUser: (id: number, patch: UserPatch) => patchUser(id, patch) } };
});

function user(patch: Partial<User> = {}): User {
  return makeUser({ id: 9, username: "kid", slug: "kid", user_type: "managed", restricted: true, enabled: false, display_name: "Ellie", plex_account_id: 500, ...patch });
}

function renderCard(value: User) {
  return renderWithProviders(<UserSharing user={value} />);
}

describe("UserSharing", () => {
  beforeEach(() => {
    patchUser.mockReset();
    patchUser.mockResolvedValue(user());
  });

  it("sends manage_sharing=false when the owner turns it off", async () => {
    renderCard(user());

    await userEvent.click(screen.getByRole("switch"));

    await waitFor(() => expect(patchUser).toHaveBeenCalledWith(9, { manage_sharing: false }));
    expect(await screen.findByText(/^saved$/i)).toBeInTheDocument();
  });

  it("says it is saving until the server answers", async () => {
    let answer = (_: User) => {};
    patchUser.mockImplementation(() => new Promise<User>((resolve) => (answer = resolve)));
    renderCard(user());

    await userEvent.click(screen.getByRole("switch"));

    expect(await screen.findByText("Saving…")).toBeVisible();
    expect(screen.getByRole("switch")).toBeDisabled();
    answer(user({ manage_sharing: false }));
    expect(await screen.findByText(/^saved$/i)).toBeVisible();
    expect(screen.queryByText("Saving…")).toBeNull();
  });

  it("says why a change was refused, and keeps showing what is saved", async () => {
    patchUser.mockRejectedValue(new ApiError(502, "Plex did not answer."));
    renderCard(user());

    await userEvent.click(screen.getByRole("switch"));

    expect(await screen.findByRole("alert")).toHaveTextContent("Plex did not answer.");
    expect(screen.getByRole("switch")).toBeChecked();
    expect(screen.queryByText(/^saved$/i)).toBeNull();
  });

  it("sends the same change again when asked, and then says it saved", async () => {
    patchUser.mockRejectedValueOnce(new ApiError(502, "Plex did not answer."));
    renderCard(user());

    await userEvent.click(screen.getByRole("switch"));
    await userEvent.click(await screen.findByRole("button", { name: "Try again" }));

    expect(await screen.findByText(/^saved$/i)).toBeInTheDocument();
    expect(patchUser).toHaveBeenCalledTimes(2);
    expect(patchUser).toHaveBeenLastCalledWith(9, { manage_sharing: false });
  });

  it("names the switch with the words printed beside it", () => {
    renderCard(user());

    expect(screen.getByRole("switch", { name: "Manage their Plex sharing settings" })).toBeInTheDocument();
  });

  it("spells out the consequence while it is off, not just when it is set", () => {
    // The cost of this setting is that the account can see other people's rows. Hidden state that
    // changes who sees what is exactly what gets forgotten and later reported as a leak, so the
    // warning is permanent, not a one-off confirmation.
    renderCard(user({ manage_sharing: false }));

    expect(
      screen.getByText(/can see other people’s rows/i),
    ).toBeInTheDocument();
  });

  it("says nothing to warn about while Shortlist is managing them", () => {
    renderCard(user());

    expect(screen.queryByText(/can see other people’s rows/i)).toBeNull();
  });

  it("offers the owner nothing to switch, because Plex gives them no share to filter", () => {
    // Rule 5: the server owner has no share filters at all. A switch here would promise a change
    // Plex cannot make.
    renderCard(user({ user_type: "owner" }));

    expect(screen.queryByRole("switch")).toBeNull();
    expect(screen.getByText(/no Plex sharing settings/i)).toBeInTheDocument();
  });
});
