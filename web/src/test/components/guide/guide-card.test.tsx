import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { GuideCard } from "@/components/guide/guide-card";
import type * as ApiModule from "@/lib/api";
import type { Collection, User } from "@/lib/types";
import { renderWithProviders } from "@/test/support/render-app";

const api = vi.hoisted(() => ({
  getSettings: vi.fn(),
  putSettings: vi.fn(),
  getUsers: vi.fn(),
  listCollections: vi.fn(),
  getChatGpt: vi.fn(),
  listWatchSnapshots: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => ({ ...(await importOriginal<typeof ApiModule>()), api }));

const owner = { id: 1, user_type: "owner", enabled: true, departed: false } as User;
const friend = { id: 2, user_type: "shared", enabled: true, departed: false } as User;
const shelfRow = {
  id: 1,
  enabled: true,
  build: "per_person",
  placement_friends: "both",
  candidate_sources: [],
} as unknown as Collection;

let settings: Record<string, unknown>;

beforeEach(() => {
  vi.resetAllMocks();
  settings = {};
  api.getSettings.mockImplementation(async () => settings);
  api.putSettings.mockImplementation(async (values: Record<string, unknown>) => {
    settings = { ...settings, ...values };
    return settings;
  });
  api.getUsers.mockResolvedValue([owner, friend]);
  api.listCollections.mockResolvedValue([shelfRow]);
  api.getChatGpt.mockResolvedValue({ status: "signed_out" });
  api.listWatchSnapshots.mockResolvedValue([]);
});

const card = () => screen.findByRole("list", { name: "Get more from Shortlist" });
const titles = async () =>
  within(await card())
    .getAllByRole("listitem")
    .map((item) => item.querySelector("p")?.textContent);

describe("Get more from Shortlist", () => {
  it("lists what is left, with links to where it is done", async () => {
    renderWithProviders(<GuideCard />);

    expect(await titles()).toEqual([
      "Build your first rows",
      "Connect an AI",
      "Make the rows yours",
      "Let people ask for titles",
      "Add a row for right after a film",
      "Email people their picks",
      "Stop seeing everyone’s rows",
    ]);
    expect(screen.getByText("1 of 7 done")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Add this row" })).toHaveAttribute(
      "href",
      "/rows/new?template=because-you-just-finished",
    );
    expect(screen.getByRole("link", { name: "Set up email" })).toHaveAttribute("href", "/settings/ask#email");
  });

  it("ticks off what the server says is done", async () => {
    settings = { "requests.enabled": true, "email.enabled": true };
    api.getChatGpt.mockResolvedValue({ status: "connected" });
    api.listCollections.mockResolvedValue([
      { ...shelfRow, placement_friends: "home", candidate_sources: ["just_finished"] },
    ]);
    renderWithProviders(<GuideCard />);

    expect(await screen.findByText("6 of 7 done")).toBeInTheDocument();
    expect(screen.getAllByRole("link").map((link) => link.textContent)).toEqual(["Open Rows"]);
  });

  it("ticks off the watching account once a history has been copied to one", async () => {
    api.listWatchSnapshots.mockResolvedValue([{ id: 1 }]);
    renderWithProviders(<GuideCard />);
    expect(await screen.findByText("2 of 7 done")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Show me how" })).not.toBeInTheDocument();
  });

  it.each([
    ["the owner has no rows", [{ ...owner, enabled: false }, friend]],
    ["the owner is the only one", [owner]],
  ])("leaves out the watching account when %s", async (_, users) => {
    api.getUsers.mockResolvedValue(users);
    renderWithProviders(<GuideCard />);
    expect(await titles()).not.toContain("Stop seeing everyone’s rows");
  });

  it("hides one item and keeps the ids already hidden", async () => {
    settings = { "dashboard.guide_hidden": ["email"] };
    renderWithProviders(<GuideCard />);
    await userEvent.click(await screen.findByRole("button", { name: "Hide Let people ask for titles" }));

    await waitFor(() => expect(screen.getByText("1 of 5 done")).toBeInTheDocument());
    expect(api.putSettings).toHaveBeenCalledWith({ "dashboard.guide_hidden": ["email", "requests"] });
  });

  it("drops Make the rows yours once Open Rows is pressed", async () => {
    renderWithProviders(<GuideCard />);
    await userEvent.click(await screen.findByRole("link", { name: "Open Rows" }));
    await waitFor(() => expect(api.putSettings).toHaveBeenCalledWith({ "dashboard.guide_hidden": ["rows"] }));
  });

  it("goes once everything is hidden", async () => {
    renderWithProviders(<GuideCard />);
    await userEvent.click(await screen.findByRole("button", { name: "Hide all" }));
    await waitFor(() => expect(screen.queryByText("Get more from Shortlist")).not.toBeInTheDocument());
  });

  it("shows nothing when a read fails", async () => {
    api.getChatGpt.mockRejectedValue(new Error("offline"));
    const { container, client } = renderWithProviders(<GuideCard />);
    await waitFor(() => {
      expect(client.isFetching()).toBe(0);
      const states = client.getQueryCache().getAll().map((query) => query.state.status);
      expect(states.filter((status) => status === "error")).toHaveLength(1);
      expect(states).not.toContain("pending");
    });
    expect(container).not.toHaveTextContent("Get more from Shortlist");
  });
});
