import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { EmailSection } from "@/components/settings/email-section";
import type * as Api from "@/lib/api";

const getEmailStatus = vi.fn();
const getEmailPreview = vi.fn();
const putSettings = vi.fn();
const patchUser = vi.fn();

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof Api>();
  return {
    ...actual,
    api: {
      getEmailStatus: () => getEmailStatus(),
      getEmailPreview: (userId: number, count: number) => getEmailPreview(userId, count),
      putSettings: (values: unknown) => putSettings(values),
      patchUser: (id: number, patch: unknown) => patchUser(id, patch),
    },
  };
});

const status = (watchlist_mode: string) => ({
  watchlist_mode,
  safe_mode: false,
  default_sender_name: "Den",
  send_time: "06:00",
  addresses_read: true,
  provider: "other",
  connected_as: "movies@example.com" as string | null,
  providers: [{ id: "other", name: "Other", how: "manual", password_url: null }],
  people: [
    { user_id: 1, name: "Alex", chosen: true as boolean | null, restricted: false, address: "a***@example.com" as string | null },
    { user_id: 2, name: "Sam", chosen: null as boolean | null, restricted: false, address: null as string | null },
  ],
});

function show(tab = "email", audience = "chosen") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[`/settings/${tab}`]}>
        <Routes>
          <Route path="/settings/:tab" element={<EmailSection settings={{ "email.audience": audience }} />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  getEmailStatus.mockReset().mockResolvedValue(status("wait"));
  getEmailPreview.mockReset().mockResolvedValue({
    subject: "1 film you might want",
    heading: "Alex, want any of these?",
    intro: "They aren't on the server yet.",
    button: "Open in Plex",
    footer: "Reply to stop.",
    titles: [{ title: "Aftersun", year: 2022, media: "movie", reason: "A quiet story.", poster_url: "" }],
  });
  putSettings.mockReset().mockResolvedValue({});
  patchUser.mockReset().mockResolvedValue({});
});

describe("Settings, Email", () => {
  it.each([
    ["wait", "It waits for you on the Requests page. Press Send there to approve it."],
    ["send_all", "It is requested without asking you, up to a weekly limit for each person."],
    ["off", "You choose: it waits for your OK on the Requests page, or it is requested without asking you."],
  ])("explains the whole idea, and what happens after a yes when Watchlist titles are set to %s", async (mode, then) => {
    getEmailStatus.mockResolvedValue(status(mode));
    show();

    const steps = within((await screen.findByText("How it works")).closest("details")!).getAllByRole("listitem");
    expect(steps).toHaveLength(4);
    expect(steps[2]).toHaveTextContent("add the title to their Plex Watchlist");
    expect(steps[3]).toHaveTextContent(then);
  });

  it("shows what the chosen person gets and says who has no address", async () => {
    show();
    expect(await screen.findByRole("heading", { name: "What Alex gets" })).toBeVisible();
    expect(await screen.findByText("Aftersun (2022)")).toBeVisible();
    const sam = screen.getByText("No email address").closest("li")!;
    expect(sam).toHaveTextContent("Sam");
    expect(within(sam).queryByRole("checkbox")).not.toBeInTheDocument();
    expect(screen.getByText(/1 person chosen/)).toBeVisible();
    expect(screen.getByRole("checkbox", { name: /Alex/ })).toBeChecked();
    expect(screen.getByText("Sent at 06:00.")).toBeVisible();
  });

  const three = () => ({
    ...status("wait"),
    people: [
      { user_id: 1, name: "Alex", chosen: false, restricted: false, address: "a***@example.com" },
      { user_id: 2, name: "Sam", chosen: null, restricted: false, address: "s***@example.com" },
      { user_id: 3, name: "Kim", chosen: null, restricted: true, address: "k***@example.com" },
    ],
  });

  it("under Everyone starts people ticked, and unticking one saves them as never", async () => {
    getEmailStatus.mockResolvedValue(three());
    show("email", "everyone");

    const sam = await screen.findByRole("checkbox", { name: /Sam/ });
    expect(sam).toBeChecked();
    expect(screen.getByRole("checkbox", { name: /Alex/ })).not.toBeChecked();
    expect(screen.queryByRole("checkbox", { name: /Kim/ })).not.toBeInTheDocument();
    expect(screen.getByText("Age limit on Plex")).toBeVisible();

    await userEvent.click(sam);

    expect(patchUser).toHaveBeenCalledWith(2, { email_picks: false });
    expect(sam).not.toBeChecked();
    expect(screen.getByText("Nobody is chosen yet, so nobody gets it.")).toBeVisible();
  });

  it("under Choose people ticking someone saves them as chosen, and a failed save unticks them", async () => {
    getEmailStatus.mockResolvedValue(three());
    patchUser.mockRejectedValue(new Error("no"));
    show();
    const sam = await screen.findByRole("checkbox", { name: /Sam/ });
    expect(sam).not.toBeChecked();
    expect(screen.getByText("Nobody is chosen yet, so nobody gets it.")).toBeVisible();

    await userEvent.click(sam);

    expect(patchUser).toHaveBeenCalledWith(2, { email_picks: true });
    expect(await screen.findByRole("button", { name: /try again|retry/i })).toBeVisible();
    expect(sam).not.toBeChecked();
  });

  it("offers a filter box only above ten people", async () => {
    const many = status("wait");
    many.people = Array.from({ length: 11 }, (_, i) => ({
      user_id: i + 1,
      name: `Person ${i + 1}`,
      chosen: null,
      restricted: false,
      address: "p***@example.com",
    }));
    getEmailStatus.mockResolvedValue(many);
    show();

    await userEvent.type(await screen.findByRole("searchbox", { name: "Filter people" }), "Person 11");

    expect(screen.getAllByRole("checkbox")).toHaveLength(1);
  });

  it("previews the person who would get it, with the subject and the sender as typed", async () => {
    const people = status("wait");
    people.people = [
      { user_id: 1, name: "Alex", chosen: true, restricted: false, address: null },
      { user_id: 2, name: "Sam", chosen: true, restricted: false, address: "s***@example.com" },
    ];
    getEmailStatus.mockResolvedValue(people);
    show();

    expect(await screen.findByRole("heading", { name: "What Sam gets" })).toBeVisible();
    expect(await screen.findByText("1 film you might want")).toBeVisible();
    expect(screen.getByText("From Den <movies@example.com>")).toBeVisible();
    expect(screen.getByLabelText("Sender name")).toHaveAttribute("placeholder", "Den");

    await userEvent.type(screen.getByLabelText("Sender name"), "Film night");

    expect(screen.getByText("From Film night <movies@example.com>")).toBeVisible();
  });

  it("cannot be switched on while Send Watchlist titles is off", async () => {
    getEmailStatus.mockResolvedValue(status("off"));
    show();
    const link = await screen.findByRole("link", { name: "Turn on Find missing titles and Send Watchlist titles first" });
    expect(link).toHaveAttribute("href", "/settings/requests#requests");
    expect(screen.getByRole("switch", { name: "Send people the email" })).toBeDisabled();
  });

  it("saves only what changed, and offers a test once saved", async () => {
    show();
    const test = await screen.findByRole("button", { name: "Send a test to me" });
    await userEvent.type(screen.getByLabelText("Sender name"), "Films");
    expect(test).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(putSettings).toHaveBeenCalledWith({ "email.from_name": "Films" });
    expect(test).toBeEnabled();
  });

  it("cannot be switched on until an account is connected, and says why", async () => {
    getEmailStatus.mockResolvedValue({ ...status("wait"), provider: "", connected_as: null });
    show();
    expect(await screen.findByText("Connect an account first.")).toBeVisible();
    expect(screen.getByRole("switch", { name: "Send people the email" })).toBeDisabled();
    // The rest of the form is reachable before connecting.
    expect(screen.getByRole("button", { name: "Choose people" })).toBeEnabled();
  });

  it("asks plex.tv nothing while another tab is showing", () => {
    show("defaults");
    expect(getEmailStatus).not.toHaveBeenCalled();
  });
});
