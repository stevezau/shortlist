import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { NamesSection } from "@/components/settings/names-section";
import { searchSettings } from "@/components/settings/sections";
import type * as Api from "@/lib/api";
import { renderWithProviders } from "@/test/support/render-app";

const putSettings = vi.fn();

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof Api>();
  return {
    ...actual,
    api: {
      getSettingDefaults: () => Promise.resolve({}),
      putSettings: (values: unknown) => putSettings(values),
    },
  };
});

const warning = /People can read your nicknames and Tautulli names here/;
const settings = { "row.user_name": "username", "email.user_name": "username" };

beforeEach(() => putSettings.mockReset().mockResolvedValue({}));

describe("Settings: what people are called", () => {
  it.each(["Name on rows and posters", "Name in emails"])(
    "warns once %s is the name in Shortlist, and saves it",
    async (group) => {
      renderWithProviders(<NamesSection settings={settings} />);
      expect(screen.queryByText(warning)).not.toBeInTheDocument();

      const choices = screen.getByRole("group", { name: group });
      await userEvent.click(within(choices).getByRole("button", { name: "Name in Shortlist" }));

      expect(screen.getByText(warning)).toBeVisible();
      const key = group === "Name in emails" ? "email.user_name" : "row.user_name";
      await waitFor(() => expect(putSettings).toHaveBeenCalledWith({ [key]: "shortlist" }), { timeout: 3000 });
    },
  );

  it("warns under each choice that shows them", () => {
    renderWithProviders(<NamesSection settings={{ "row.user_name": "shortlist", "email.user_name": "shortlist" }} />);

    expect(screen.getAllByText(warning)).toHaveLength(2);
  });

  it("is found by searching the settings for a Tautulli name or notes", () => {
    for (const query of ["tautulli", "notes", "what people are called"]) {
      expect(searchSettings(query).map((entry) => entry.to)).toContain("/settings/defaults#names");
    }
  });
});
