import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { searchSettings } from "@/components/settings/sections";
import { AutoEnableCard } from "@/components/users/auto-enable-card";
import type * as ApiModule from "@/lib/api";
import type { Settings } from "@/lib/types";
import { renderWithProviders } from "@/test/support/render-app";

const { getSettings, putSettings } = vi.hoisted(() => ({
  getSettings: vi.fn<() => Promise<Settings>>(),
  putSettings: vi.fn<(values: Settings) => Promise<Settings>>(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: { ...actual.api, getSettings: () => getSettings(), putSettings: (values: Settings) => putSettings(values) },
  };
});

const NAME = "Turn new people on automatically";

beforeEach(() => {
  getSettings.mockReset();
  getSettings.mockResolvedValue({ "users.auto_enable": false });
  putSettings.mockReset();
});

describe("AutoEnableCard", () => {
  it("saves the setting the moment it is flipped", async () => {
    putSettings.mockResolvedValue({ "users.auto_enable": true });
    renderWithProviders(<AutoEnableCard />);
    const toggle = await screen.findByRole("switch", { name: NAME });
    expect(toggle).not.toBeChecked();

    await userEvent.click(toggle);

    await waitFor(() => expect(putSettings).toHaveBeenCalledWith({ "users.auto_enable": true }));
  });

  it("shows a saved on, and turns it off", async () => {
    getSettings.mockResolvedValue({ "users.auto_enable": true });
    putSettings.mockResolvedValue({ "users.auto_enable": false });
    renderWithProviders(<AutoEnableCard />);
    const toggle = await screen.findByRole("switch", { name: NAME });
    expect(toggle).toBeChecked();

    await userEvent.click(toggle);

    await waitFor(() => expect(putSettings).toHaveBeenCalledWith({ "users.auto_enable": false }));
  });

  it("says the setting couldn’t be read, and reads it again on Try again", async () => {
    getSettings.mockRejectedValueOnce(new Error("boom"));
    renderWithProviders(<AutoEnableCard />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn’t read this setting");
    expect(screen.queryByRole("switch")).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Try again" }));

    expect(await screen.findByRole("switch", { name: NAME })).toBeInTheDocument();
  });

  it("says a save failed and sends it again on Try again", async () => {
    putSettings.mockRejectedValueOnce(new Error("boom")).mockResolvedValue({ "users.auto_enable": true });
    renderWithProviders(<AutoEnableCard />);
    await userEvent.click(await screen.findByRole("switch", { name: NAME }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn’t save this setting");

    await userEvent.click(screen.getByRole("button", { name: "Try again" }));

    await waitFor(() => expect(putSettings).toHaveBeenCalledTimes(2));
    expect(putSettings).toHaveBeenLastCalledWith({ "users.auto_enable": true });
  });

  it("is found by the settings search, on the Users page", () => {
    expect(searchSettings("new people")).toContainEqual(expect.objectContaining({ label: NAME, to: "/users" }));
  });
});
