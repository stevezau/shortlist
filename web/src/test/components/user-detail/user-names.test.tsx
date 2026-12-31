import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { UserNames } from "@/components/user-detail/user-names";
import type * as Api from "@/lib/api";
import { renderWithProviders } from "@/test/support/render-app";
import { makeUser } from "@/test/support/user-fixtures";

const getSettings = vi.fn();
const patchUser = vi.fn();

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof Api>();
  return {
    ...actual,
    api: {
      getSettings: () => getSettings(),
      patchUser: (id: number, patch: unknown) => patchUser(id, patch),
    },
  };
});

const user = makeUser({
  username: "luke_88",
  nickname: "Luke (Eric's mate)",
  display_name: "Luke (Eric's mate)",
  called: {
    screens: { name: "Luke (Eric's mate)", source: "nickname", order: ["nickname", "tautulli", "username"] },
    rows: { name: "luke_88", source: "username", order: ["shown_name", "username"] },
    emails: { name: "luke_88", source: "username", order: ["shown_name", "username"] },
  },
});

beforeEach(() => {
  getSettings.mockReset().mockResolvedValue({ "row.user_name": "username", "email.user_name": "username" });
  patchUser.mockReset().mockResolvedValue({});
});

describe("A person's names", () => {
  it("says what they are called in each place, and which source is in use", () => {
    renderWithProviders(<UserNames user={user} />);

    const lines = screen.getAllByRole("definition").map((line) => line.textContent);
    expect(lines).toEqual([
      "Luke (Eric's mate)",
      "Nickname (in use)→Tautulli name→Plex username",
      "luke_88",
      "Name they see→Plex username (in use)",
      "luke_88",
      "Name they see→Plex username (in use)",
    ]);
    expect(screen.getByRole("link", { name: "Change it for everyone" })).toHaveAttribute(
      "href",
      "/settings/defaults#names",
    );
  });

  it("saves the name they see when the field is left", async () => {
    renderWithProviders(<UserNames user={user} />);
    const field = screen.getByRole("textbox", { name: "Name they see" });
    expect(field).toHaveAttribute("placeholder", "luke_88");

    await userEvent.type(field, "Luke");
    await userEvent.tab();

    expect(patchUser).toHaveBeenCalledWith(user.id, { shown_name: "Luke" });
  });

  it.each([
    ["username", "Only you see this."],
    ["shortlist", "People see it too where Name in Shortlist is chosen."],
  ])("with emails on %s says who sees the nickname", async (emails, help) => {
    getSettings.mockResolvedValue({ "row.user_name": "username", "email.user_name": emails });
    renderWithProviders(<UserNames user={user} />);

    await waitFor(() => expect(screen.getByText(help)).toBeVisible());
  });
});
