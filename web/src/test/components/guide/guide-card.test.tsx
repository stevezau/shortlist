import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { GuideCard } from "@/components/guide/guide-card";
import type * as ApiModule from "@/lib/api";
import { queryKeys } from "@/lib/queries";
import type { Collection, User } from "@/lib/types";
import { renderWithProviders } from "@/test/support/render-app";

const api = vi.hoisted(() => ({
  getSettings: vi.fn(),
  putSettings: vi.fn(),
  getUsers: vi.fn(),
  listCollections: vi.fn(),
  getPlans: vi.fn(),
  listWatchSnapshots: vi.fn(),
  getAssistantStatus: vi.fn(),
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

const noPlan = { choices: [], plan: null, sign_in: null };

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
  api.getPlans.mockResolvedValue(noPlan);
  api.listWatchSnapshots.mockResolvedValue([]);
  api.getAssistantStatus.mockResolvedValue({ enabled: false });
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
      "Manage Shortlist from your AI app",
      "Make the rows yours",
      "Let people ask for titles",
      "Add a row for right after a film",
      "Email people their picks",
      "Stop seeing everyone’s rows",
    ]);
    expect(screen.getByText("1 of 8 done")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Add this row" })).toHaveAttribute(
      "href",
      "/rows/new?template=because-you-just-finished",
    );
    expect(screen.getByRole("link", { name: "Set up email" })).toHaveAttribute("href", "/settings/requests#email");
  });

  it("ticks off what the server says is done", async () => {
    settings = { "requests.enabled": true, "email.enabled": true, "curator.provider": "plan" };
    api.getAssistantStatus.mockResolvedValue({ enabled: true });
    api.getPlans.mockResolvedValue({ ...noPlan, plan: { id: "claude", title: "Claude", connected: true } });
    api.listCollections.mockResolvedValue([
      { ...shelfRow, placement_friends: "home", candidate_sources: ["just_finished"] },
    ]);
    renderWithProviders(<GuideCard />);

    expect(await screen.findByText("7 of 9 done")).toBeInTheDocument();
    expect(screen.getAllByRole("link").map((link) => link.textContent)).toEqual(["Get ideas", "Open Rows"]);
  });

  it("leaves out only the AI app when its state can't be read", async () => {
    api.getAssistantStatus.mockRejectedValue(new Error("offline"));
    renderWithProviders(<GuideCard />);
    expect(await titles()).toContain("Make the rows yours");
    expect(await titles()).not.toContain("Manage Shortlist from your AI app");
  });

  it("ticks off the watching account once a history has been copied to one", async () => {
    api.listWatchSnapshots.mockResolvedValue([{ id: 1 }]);
    renderWithProviders(<GuideCard />);
    expect(await screen.findByText("2 of 8 done")).toBeInTheDocument();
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

    await waitFor(() => expect(screen.getByText("1 of 6 done")).toBeInTheDocument());
    expect(api.putSettings).toHaveBeenCalledWith({ "dashboard.guide_hidden": ["email", "requests"] });
  });

  it("drops Make the rows yours once Open Rows is pressed", async () => {
    renderWithProviders(<GuideCard />);
    await userEvent.click(await screen.findByRole("link", { name: "Open Rows" }));
    await waitFor(() => expect(api.putSettings).toHaveBeenCalledWith({ "dashboard.guide_hidden": ["rows"] }));
  });

  it("points to ideas for rows once there is an AI, until they are opened", async () => {
    settings = { "curator.provider": "plan" };
    api.getPlans.mockResolvedValue({ ...noPlan, plan: { id: "claude", title: "Claude", connected: true } });
    renderWithProviders(<GuideCard />);
    const link = await screen.findByRole("link", { name: "Get ideas" });
    expect(link).toHaveAttribute("href", "/rows/suggested");
    await userEvent.click(link);
    await waitFor(() => expect(api.putSettings).toHaveBeenCalledWith({ "dashboard.guide_hidden": ["ideas"] }));
  });

  it("goes once everything is hidden", async () => {
    renderWithProviders(<GuideCard />);
    await userEvent.click(await screen.findByRole("button", { name: "Hide all" }));
    await waitFor(() => expect(screen.queryByText("Get more from Shortlist")).not.toBeInTheDocument());
  });

  it("shows nothing when a read fails", async () => {
    api.getPlans.mockRejectedValue(new Error("offline"));
    const { container, client } = renderWithProviders(<GuideCard />);
    await waitFor(() => expect(client.getQueryState(queryKeys.plans)?.status).toBe("error"));
    await waitFor(() => expect(client.isFetching()).toBe(0));
    expect(container).toBeEmptyDOMElement();
  });
});
