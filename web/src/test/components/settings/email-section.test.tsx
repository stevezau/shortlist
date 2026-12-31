import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { EmailSection } from "@/components/settings/email-section";
import { ApiError } from "@/lib/api";
import type * as Api from "@/lib/api";
import type { Settings } from "@/lib/types";
import { wallClock } from "@/lib/when";

import { emailShows, openTab, withHtml } from "./email-preview-support";

const getEmailStatus = vi.fn();
const getEmailPreview = vi.fn();
const putSettings = vi.fn();
const patchUser = vi.fn();
const uploadEmailImage = vi.fn();

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof Api>();
  return {
    ...actual,
    api: {
      getEmailStatus: () => getEmailStatus(),
      getEmailPreview: (userId: number) => getEmailPreview(userId),
      putSettings: (values: unknown) => putSettings(values),
      patchUser: (id: number, patch: unknown) => patchUser(id, patch),
      uploadEmailImage: (file: File) => uploadEmailImage(file),
      emailImageUrl: (version: string) => `/api/email/image?v=${version}`,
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

const READY = { "requests.enabled": true, "requests.watchlist_mode": "wait" };

function show(tab = "requests#email", audience = "chosen", settings: Settings = READY) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[`/settings/${tab}`]}>
        <Routes>
          <Route path="/settings/:tab" element={<EmailSection settings={{ ...settings, "email.audience": audience }} />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const openWording = () => openTab("Words");

beforeEach(() => {
  getEmailStatus.mockReset().mockResolvedValue(status("wait"));
  getEmailPreview.mockReset().mockResolvedValue(withHtml({
    subject: "1 film you might want",
    heading: "Alex, want any of these?",
    intro: "They aren't on the server yet.",
    button: "Open in Plex",
    footer: "Reply to stop.",
    titles: [{ title: "Aftersun", year: 2022, media: "movie", reason: "A quiet story.", poster_url: "" }],
    ready: [],
  }));
  putSettings.mockReset().mockResolvedValue({});
  patchUser.mockReset().mockResolvedValue({});
});

describe("Settings, Requests, Email", () => {
  it("shows what the chosen person gets and says who has no address", async () => {
    show();
    await openTab("Sending");
    expect(await screen.findByRole("heading", { name: "What Alex gets" })).toBeVisible();
    await emailShows("Aftersun (2022)");
    const sam = screen.getByText("No email address").closest("li")!;
    expect(sam).toHaveTextContent("Sam");
    expect(within(sam).queryByRole("checkbox")).not.toBeInTheDocument();
    expect(screen.getByText(/1 person chosen/)).toBeVisible();
    expect(screen.getByRole("checkbox", { name: /Alex/ })).toBeChecked();
    expect(screen.getByLabelText("Time")).toHaveValue("06:00");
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
    show("requests#email", "everyone");
    await openTab("Sending");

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
    await openTab("Sending");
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
    await openTab("Sending");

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
    await openWording();
    expect(screen.getByLabelText("Sender name")).toHaveAttribute("placeholder", "Den");

    await userEvent.type(screen.getByLabelText("Sender name"), "Film night");

    expect(screen.getByText("From Film night <movies@example.com>")).toBeVisible();
  });

  it.each([
    [{ "requests.enabled": false, "requests.watchlist_mode": "wait" }, "Turn on Find missing titles first", "/settings/requests#requests"],
    [{ "requests.enabled": true, "requests.watchlist_mode": "off" }, "First choose what happens under Watchlist requests", "/settings/requests#watchlist-requests"],
  ])("names the one thing to switch on before the email can be", async (settings, words, to) => {
    show("requests#email", "chosen", settings);
    expect(await screen.findByRole("link", { name: words })).toHaveAttribute("href", to);
    expect(screen.getByRole("switch", { name: "Send people the email" })).toBeDisabled();
  });

  it("saves only what changed, and offers a test once saved", async () => {
    show();
    await openTab("Sending");
    const test = await screen.findByRole("button", { name: "Send a test to me" });
    await openWording();
    await userEvent.type(screen.getByLabelText("Sender name"), "Films");
    await openTab("Sending");
    expect(test).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Save email" }));
    expect(putSettings).toHaveBeenCalledWith({ "email.from_name": "Films" });
    expect(test).toBeEnabled();
  });

  it("cannot be switched on until an account is connected, and says why", async () => {
    getEmailStatus.mockResolvedValue({ ...status("wait"), provider: "", connected_as: null });
    show();
    await openTab("Sending");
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

describe("Settings, Email: the switch's line, the tabs and the save bar", () => {
  const next = "2027-01-01T07:00";
  const on = { ...READY, "email.enabled": true };

  it("counts who gets it from the ticks, and shows the server's time as written", async () => {
    getEmailStatus.mockResolvedValue({ ...status("wait"), next_send: next });
    show("requests#email", "everyone", on);

    // Sam has no address, so only Alex gets it.
    expect(await screen.findByText(`1 person gets it. Next email: ${wallClock(next)}`)).toBeVisible();
    expect(wallClock(next)).toMatch(/Friday.*7:00/);

    await openTab("Sending");
    await userEvent.click(screen.getByRole("button", { name: "Nobody yet" }));

    expect(screen.getByText("Nobody is chosen yet, so nothing is sent.")).toBeVisible();
  });

  it("names no time once the schedule is changed and not saved, and Discard brings it back", async () => {
    getEmailStatus.mockResolvedValue({ ...status("wait"), next_send: next });
    show("requests#email", "everyone", on);
    await openTab("Sending");
    expect(screen.queryByRole("button", { name: "Save email" })).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Every 2 weeks" }));
    await userEvent.type(screen.getByLabelText("Web address of Shortlist (optional)"), "https://a.example.com");

    expect(screen.getByText("1 person gets it.")).toBeVisible();
    expect(screen.getByText("2 changes not saved")).toBeVisible();

    await userEvent.click(screen.getByRole("button", { name: "Discard" }));

    expect(screen.getByLabelText("Web address of Shortlist (optional)")).toHaveValue("");
    expect(screen.getByText(`1 person gets it. Next email: ${wallClock(next)}`)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Save email" })).not.toBeInTheDocument();
    expect(putSettings).not.toHaveBeenCalled();
  });

  it("says it is off", async () => {
    show();
    expect(await screen.findByText("Off. Nothing is sent on a schedule.")).toBeVisible();
  });

  it("opens on What's in it with an account, moves between tabs by keyboard, and keeps what was typed", async () => {
    show();
    const first = await screen.findByRole("tab", { name: "What’s in it" });
    expect(first).toHaveAttribute("aria-selected", "true");

    first.focus();
    await userEvent.keyboard("{ArrowRight}");
    expect(screen.getByRole("tab", { name: "Words" })).toHaveFocus();
    await userEvent.type(screen.getByRole("textbox", { name: "Sender name" }), "Films");
    await openTab("Sending");
    await openTab("Words");

    expect(screen.getByRole("textbox", { name: "Sender name" })).toHaveValue("Films");
  });

  it("asks for an account above the tabs with none connected", async () => {
    getEmailStatus.mockResolvedValue({ ...status("wait"), provider: "", connected_as: null });
    show();
    expect(await screen.findByRole("radiogroup", { name: "Send from" })).toBeVisible();
    expect(screen.getByRole("tab", { name: "What’s in it" })).toHaveAttribute("aria-selected", "true");
  });

  it("puts a name at the cursor of the box last typed in, the subject to begin with", async () => {
    show();
    await openTab("Words");
    const chip = (name: string) => userEvent.click(screen.getByRole("button", { name }));

    await chip("{month} January");
    expect(screen.getByLabelText("Subject")).toHaveValue("{month}");

    const message = screen.getByRole<HTMLTextAreaElement>("textbox", { name: "Your message" });
    await userEvent.type(message, "Hi !");
    message.setSelectionRange(3, 3);
    await chip("{user} their Plex username");

    expect(message).toHaveValue("Hi {user}!");
    expect(message).toHaveFocus();
    expect(message.selectionStart).toBe(9);
  });

  it("shows a refused schedule as the server's own sentence", async () => {
    putSettings.mockRejectedValue(new ApiError(422, "email.send_cron: An email goes once a week at most. Choose one day a week, or dates 7 days or more apart."));
    show();
    await openTab("Sending");
    await userEvent.click(screen.getByRole("button", { name: "Every 2 weeks" }));
    await userEvent.click(screen.getByRole("button", { name: "Save email" }));

    expect(await screen.findByText("An email goes once a week at most. Choose one day a week, or dates 7 days or more apart.")).toBeVisible();
  });

  it("saves leaving out people who have gone quiet", async () => {
    show();
    await openTab("Sending");
    await userEvent.click(screen.getByRole("switch", { name: "Skip people who have gone quiet" }));
    await userEvent.click(screen.getByRole("button", { name: "Save email" }));

    expect(putSettings).toHaveBeenCalledWith({ "email.skip_quiet": true });
  });

  it("empties the image's web address when the image is replaced, with nothing left to save", async () => {
    getEmailStatus.mockResolvedValue({ ...status("wait"), image_version: "1" });
    uploadEmailImage.mockResolvedValue({ ok: true, image_version: "2", image_url: "" });
    show("requests#email", "chosen", { ...READY, "email.image_url": "https://example.com/old.jpg" });
    await openTab("Look");
    const address = await screen.findByLabelText("Web address of this image (optional)");
    expect(address).toHaveValue("https://example.com/old.jpg");

    await userEvent.upload(
      screen.getByLabelText("Image for the email"),
      new File(["x"], "logo.png", { type: "image/png" }),
    );

    await waitFor(() => expect(address).toHaveValue(""));
    expect(screen.queryByRole("button", { name: "Save email" })).not.toBeInTheDocument();
  });

  it("names a refused image address as the page does", async () => {
    putSettings.mockRejectedValue(new ApiError(422, "email.image_url: must be an https address"));
    getEmailStatus.mockResolvedValue({ ...status("wait"), image_version: "1" });
    show();
    await openTab("Look");
    await userEvent.type(await screen.findByLabelText("Web address of this image (optional)"), "http://a.b/c.png");
    await userEvent.click(screen.getByRole("button", { name: "Save email" }));

    expect(await screen.findByText("Web address of this image must be an https address")).toBeVisible();
  });

  it("draws the preview at phone width when asked", async () => {
    show();
    const card = () => screen.getByTitle(/^The email: /).parentElement;
    await screen.findByTitle(/^The email: /);
    expect(card()).not.toHaveClass("max-w-[360px]");

    await userEvent.click(screen.getByRole("button", { name: "Phone" }));

    expect(card()).toHaveClass("max-w-[360px]");
  });
});
