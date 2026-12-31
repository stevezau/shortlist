import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { UserNames } from "@/components/user-detail/user-names";
import type * as Api from "@/lib/api";
import { renderWithProviders } from "@/test/support/render-app";
import { makeUser } from "@/test/support/user-fixtures";

const patchUser = vi.fn();

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof Api>();
  return {
    ...actual,
    api: {
      patchUser: (id: number, patch: unknown) => patchUser(id, patch),
    },
  };
});

const user = makeUser({
  username: "quinn_88",
  nickname: "Quinn (Otto's mate)",
  display_name: "Quinn (Otto's mate)",
  called: {
    screens: { name: "Quinn (Otto's mate)", source: "nickname", order: ["nickname", "tautulli", "username"] },
    rows: { name: "quinn_88", source: "username", order: ["shown_name", "username"] },
    emails: { name: "quinn_88", source: "username", order: ["shown_name", "username"] },
  },
});

beforeEach(() => {
  patchUser.mockReset().mockResolvedValue({});
});

describe("A person's names", () => {
  it("says what they are called in each place, and which source is in use", () => {
    renderWithProviders(<UserNames user={user} />);

    const lines = screen.getAllByRole("definition").map((line) => line.textContent);
    expect(lines).toEqual([
      "Quinn (Otto's mate)",
      "Nickname (in use)→Tautulli name→Plex username",
      "quinn_88",
      "Name they see→Plex username (in use)",
      "quinn_88",
      "Name they see→Plex username (in use)",
    ]);
    expect(screen.getByRole("link", { name: "Choose what rows and emails use for everyone" })).toHaveAttribute(
      "href",
      "/settings/defaults#names",
    );
  });

  it("saves the name they see when the field is left", async () => {
    renderWithProviders(<UserNames user={user} />);
    const field = screen.getByRole("textbox", { name: "Name they see" });
    expect(field).toHaveAttribute("placeholder", "quinn_88");

    await userEvent.type(field, "Quinn");
    await userEvent.tab();

    expect(patchUser).toHaveBeenCalledWith(user.id, { shown_name: "Quinn" });
  });

  const PRIVATE = ["shown_name", "username"];
  const SHARED = ["shown_name", "nickname", "tautulli", "username"];
  const SEEN = "People can see this too. The lines below show where.";

  it.each([
    ["neither order holds it", PRIVATE, PRIVATE, "", "Only you see this."],
    ["emails hold it", PRIVATE, SHARED, "", SEEN],
    ["rows hold it", SHARED, PRIVATE, "", SEEN],
    ["a name they see is typed", SHARED, SHARED, "Quinn", "Only you see this."],
  ])("says who sees the nickname when %s", (_when, rows, emails, shown_name, help) => {
    const called = {
      screens: user.called.screens,
      rows: { ...user.called.rows, order: rows },
      emails: { ...user.called.emails, order: emails },
    };
    renderWithProviders(<UserNames user={{ ...user, shown_name, called }} />);

    expect(screen.getByText(help)).toBeVisible();
  });
});
