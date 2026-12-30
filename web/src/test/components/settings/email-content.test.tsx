import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { EmailSection } from "@/components/settings/email-section";
import { ApiError } from "@/lib/api";
import type * as Api from "@/lib/api";
import type { EmailDraft, Settings } from "@/lib/types";

import { emailLacks, emailShows, openTab, withHtml } from "./email-preview-support";

const getEmailPreview = vi.fn();
const putSettings = vi.fn();
const getRuns = vi.fn();
const getSchedule = vi.fn();
const startRun = vi.fn();

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof Api>();
  return {
    ...actual,
    api: {
      getEmailStatus: () =>
        Promise.resolve({
          watchlist_mode: "wait",
          safe_mode: false,
          default_sender_name: "Den",
          send_time: "06:00",
          addresses_read: true,
          provider: "other",
          connected_as: "movies@example.com",
          providers: [{ id: "other", name: "Other", how: "manual", password_url: null }],
          people: [
            { user_id: 1, name: "Alex", chosen: true, restricted: false, address: "a***@example.com", stopped: false },
          ],
        }),
      getEmailPreview: (...args: unknown[]) => getEmailPreview(...args),
      putSettings: (values: unknown) => putSettings(values),
      getRuns: () => getRuns(),
      getSchedule: () => getSchedule(),
      startRun: (body: unknown) => startRun(body),
    },
  };
});

const title = (name: string, rating_key: number) => ({
  title: name,
  year: 2022,
  media: "movie",
  reason: `Why ${name}.`,
  poster_url: "",
  genres: "Drama",
  rating_key,
});

/** What the server answers for a person with one title of each kind. */
function built(draft: EmailDraft, has = { ready: 1, ask: 1 }) {
  const ready = draft.ready_count && has.ready ? [title("Held", 77)] : [];
  const titles = draft.count && has.ask ? [title("Lacking", 0)] : [];
  const both = ready.length > 0 && titles.length > 0;
  return withHtml({
    subject: "Films you might like",
    heading: "Alex, want any of these?",
    note: "",
    intro: "Picked for you.",
    standard_intro: "Tap it.",
    standard_ready_text: "Press play any time.",
    button: draft.request_in === "overseerr" ? "Request it" : "Open in Plex",
    watch_button: "Watch on Plex",
    ready_heading: both ? "Ready to watch" : "",
    ready_text: both ? "Press play any time." : "",
    ask_heading: both ? "Request this one" : "",
    ask_text: both ? "Tap it." : "",
    more: "More on IMDb",
    footer: "Reply to stop.",
    titles,
    ready,
  });
}

const READY: Settings = { "requests.enabled": true, "requests.watchlist_mode": "wait", "email.audience": "chosen" };

function show(settings: Settings = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/settings/requests#email"]}>
        <Routes>
          <Route path="/settings/:tab" element={<EmailSection settings={{ ...READY, ...settings }} />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const pick = async (group: string, option: string) =>
  userEvent.click(within(await screen.findByRole("group", { name: group })).getByRole("button", { name: option }));
const theSwitch = () => screen.findByRole("switch", { name: "Send people the email" });

beforeEach(() => {
  getEmailPreview.mockReset().mockImplementation((_id: number, draft: EmailDraft) => Promise.resolve(built(draft)));
  putSettings.mockReset().mockImplementation((values: Settings) => Promise.resolve({ ...READY, ...values }));
  getRuns.mockReset().mockResolvedValue([]);
  getSchedule.mockReset().mockResolvedValue({ rows: [], jobs: [] });
  startRun.mockReset().mockResolvedValue({ run_id: 5 });
});

describe("Settings, Email: what each email holds", () => {
  it("starts with only titles to request, and previews both kinds once chosen", async () => {
    show();
    await emailShows("Lacking (2022)");
    emailLacks("Held (2022)");

    await pick("Titles ready to watch", "3");

    await emailShows("Held (2022)");
    await emailShows("Watch on Plex");
    await emailShows("Request this one");
    await pick("Titles to request", "2");
    await userEvent.click(screen.getByRole("button", { name: "Save email" }));
    expect(putSettings).toHaveBeenCalledWith({ "email.ready_count": 3, "email.count": 2 });
  });

  it("shows the email the server drew, where no script runs and nothing can be pressed", async () => {
    show();
    const email = await screen.findByTitle("The email: Films you might like");
    expect(email).toHaveAttribute("sandbox", "allow-same-origin");
    expect(email).toHaveAttribute("tabindex", "-1");
    expect(email).toHaveClass("pointer-events-none");
    // It is as tall as the email, so it never needs a scroll bar of its own.
    expect(email).toHaveAttribute("scrolling", "no");
  });

  it("previews the style and the button colour before they are saved", async () => {
    show();
    await openTab("Look");
    await pick("Style", "Dark");
    fireEvent.input(screen.getByLabelText("Watch button"), { target: { value: "#d92b40" } });

    await waitFor(() =>
      expect(getEmailPreview).toHaveBeenLastCalledWith(1, expect.objectContaining({ style: "dark", button_color: "#d92b40" })),
    );
    await userEvent.click(screen.getByRole("button", { name: "Watch button: use the standard colour" }));
    await userEvent.click(screen.getByRole("button", { name: "Save email" }));
    expect(putSettings).toHaveBeenCalledWith({ "email.style": "dark" });
  });

  it("needs nothing about requests when every title is ready to watch", async () => {
    show({ "requests.enabled": false, "email.ready_count": 3 });
    expect(await theSwitch()).toBeDisabled();
    expect(screen.getByText(/or set Titles to request to None/)).toBeVisible();
    // The preview is what would go now: without the titles nobody could ask for.
    await emailShows("Held (2022)");
    emailLacks("Lacking (2022)");
    expect(screen.getByText(/The titles to request are left out for now/)).toBeVisible();

    await pick("Titles to request", "None");

    expect(await theSwitch()).toBeEnabled();
    expect(screen.queryByRole("group", { name: "How they request one" })).not.toBeInTheDocument();
    await openTab("Words");
    expect(screen.queryByLabelText("How to ask")).not.toBeInTheDocument();
  });

  it("previews movies only or shows only before the choice is saved, and saves it", async () => {
    show();
    expect(await screen.findByRole("switch", { name: "At least one of each" })).not.toBeChecked();

    await pick("Movies or shows", "Shows");

    await waitFor(() => expect(getEmailPreview).toHaveBeenLastCalledWith(1, expect.objectContaining({ media: "show" })));
    expect(screen.queryByRole("switch", { name: "At least one of each" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Save email" }));
    expect(putSettings).toHaveBeenCalledWith({ "email.media": "show" });
  });

  it("offers the owner's own words over titles ready to watch once the email holds some", async () => {
    show();
    await openTab("Words");
    expect(screen.queryByRole("textbox", { name: "How to watch" })).not.toBeInTheDocument();
    await openTab("What’s in it");
    await pick("Titles ready to watch", "2");
    await openTab("Words");

    const box = await screen.findByRole("textbox", { name: "How to watch" });
    await waitFor(() => expect(box).toHaveAttribute("placeholder", "Press play any time."));
    expect(box.compareDocumentPosition(screen.getByRole("textbox", { name: "How to ask" }))).toBe(
      Node.DOCUMENT_POSITION_FOLLOWING,
    );
    await userEvent.type(box, "Enjoy");

    await waitFor(() => expect(getEmailPreview).toHaveBeenLastCalledWith(1, expect.objectContaining({ ready_text: "Enjoy" })));
    await userEvent.click(screen.getByRole("button", { name: "Save email" }));
    expect(putSettings).toHaveBeenCalledWith({ "email.ready_count": 2, "email.ready_text": "Enjoy" });
  });

  it("leaves the standard words out once switched off, and promises none in the empty boxes", async () => {
    show({ "email.ready_count": 2 });
    await openTab("Words");
    const watch = await screen.findByRole("textbox", { name: "How to watch" });
    const ask = screen.getByRole("textbox", { name: "How to ask" });
    await waitFor(() => expect(watch).toHaveAttribute("placeholder", "Press play any time."));
    expect(ask).toHaveAttribute("placeholder", "Tap it.");

    await userEvent.click(screen.getByRole("switch", { name: "Use standard words for empty boxes" }));

    expect(watch).toHaveAttribute("placeholder", "Left out");
    expect(ask).toHaveAttribute("placeholder", "Left out");
    expect(screen.queryByRole("button", { name: "Edit these words" })).not.toBeInTheDocument();
    await waitFor(() => expect(getEmailPreview).toHaveBeenLastCalledWith(1, expect.objectContaining({ standard_words: false })));
    await userEvent.click(screen.getByRole("button", { name: "Save email" }));
    expect(putSettings).toHaveBeenCalledWith({ "email.standard_words": false });
  });

  it("previews the request button colour and what is on each title before they are saved, and saves them", async () => {
    show();
    await openTab("Look");
    fireEvent.input(screen.getByLabelText("Request button"), { target: { value: "#4f46e5" } });
    await openTab("What’s in it");
    for (const name of ["Link to IMDb", "Movie or Show label", "What it’s about", "Why it was picked", "Genres"]) {
      await userEvent.click(screen.getByRole("switch", { name }));
    }

    const chosen = {
      request_button_color: "#4f46e5",
      imdb_links: false,
      kind_labels: true,
      descriptions: true,
      reasons: false,
      genres: false,
    };
    await waitFor(() => expect(getEmailPreview).toHaveBeenLastCalledWith(1, expect.objectContaining(chosen)));
    await userEvent.click(screen.getByRole("button", { name: "Save email" }));
    expect(putSettings).toHaveBeenCalledWith({
      "email.request_button_color": "#4f46e5",
      "email.imdb_links": false,
      "email.kind_labels": true,
      "email.descriptions": true,
      "email.reasons": false,
      "email.genres": false,
    });
  });

  it("previews at least one of each once asked for, and saves it", async () => {
    show();
    await userEvent.click(await screen.findByRole("switch", { name: "At least one of each" }));

    await waitFor(() => expect(getEmailPreview).toHaveBeenLastCalledWith(1, expect.objectContaining({ one_of_each: true })));
    await userEvent.click(screen.getByRole("button", { name: "Save email" }));
    expect(putSettings).toHaveBeenCalledWith({ "email.one_of_each": true });
  });

  it("cannot be switched on with no titles at all", async () => {
    show();
    await pick("Titles to request", "None");
    expect(await theSwitch()).toBeDisabled();
    expect(screen.getByText("Choose at least one title below.")).toBeVisible();
    expect(screen.queryByText(/nothing to suggest/)).not.toBeInTheDocument();
  });

  it("asks for Overseerr's address once it is chosen, and keeps what the server saved", async () => {
    putSettings.mockResolvedValue({ ...READY, "email.request_in": "overseerr", "email.overseerr_url": "https://requests.example.com" });
    show({ "requests.watchlist_mode": "off" });
    await pick("How they request one", "Overseerr");
    expect(screen.getByText("Enter the web address of Overseerr below.")).toBeVisible();
    await emailShows("Request it");

    const address = screen.getByLabelText("Web address of Overseerr");
    await userEvent.type(address, "https://requests.example.com/login");
    expect(await theSwitch()).toBeEnabled();
    await userEvent.click(screen.getByRole("button", { name: "Save email" }));

    expect(putSettings).toHaveBeenCalledWith({
      "email.request_in": "overseerr",
      "email.overseerr_url": "https://requests.example.com/login",
    });
    await waitFor(() => expect(address).toHaveValue("https://requests.example.com"));
  });

  it("takes the owner's own section titles and buttons, previews them and saves them", async () => {
    show({ "email.ready_count": 2 });
    await openTab("Words");
    const ready = "Titles ready to watch";
    await userEvent.type(screen.getByRole("textbox", { name: `Section title ${ready}` }), "Tonight");
    await userEvent.type(screen.getByRole("textbox", { name: `Button ${ready}` }), "Play it");
    await userEvent.type(screen.getByRole("textbox", { name: "Section title Titles to request" }), "Ask for");
    await userEvent.type(screen.getByRole("textbox", { name: "Button Titles to request" }), "Want it");

    const typed = { ready_heading: "Tonight", ready_button: "Play it", ask_heading: "Ask for", ask_button: "Want it" };
    await waitFor(() => expect(getEmailPreview).toHaveBeenLastCalledWith(1, expect.objectContaining(typed)));
    await userEvent.click(screen.getByRole("button", { name: "Save email" }));
    expect(putSettings).toHaveBeenCalledWith({
      "email.ready_heading": "Tonight",
      "email.ready_button": "Play it",
      "email.ask_heading": "Ask for",
      "email.ask_button": "Want it",
    });
  });

  it("calls a refused Overseerr address by its name on the page", async () => {
    putSettings.mockRejectedValue(new ApiError(422, "email.overseerr_url: must be an http or https address"));
    show({ "email.request_in": "overseerr" });
    await userEvent.type(await screen.findByLabelText("Web address of Overseerr"), "requests");
    await userEvent.click(screen.getByRole("button", { name: "Save email" }));
    expect(await screen.findByText("Web address of Overseerr must be an http or https address")).toBeVisible();
  });
});

describe("Settings, Email: a preview with nothing in it", () => {
  const nothing = (has: { ready: number; ask: number }) =>
    getEmailPreview.mockImplementation((_id: number, draft: EmailDraft) => Promise.resolve(built(draft, has)));

  it("says when the next run is, runs the rows, and shows the titles once they have run", async () => {
    nothing({ ready: 0, ask: 0 });
    const soon = new Date(Date.now() + 86_400_000);
    soon.setHours(4, 0, 0, 0);
    getSchedule.mockResolvedValue({ rows: [{ cron: "0 4 * * *", next_run: soon.toISOString() }], jobs: [] });
    show();
    expect(await screen.findByText("There is nothing to suggest to Alex yet, so they would get no email.")).toBeVisible();
    expect(await screen.findByText(/The next run is tomorrow/)).toBeVisible();

    getRuns.mockResolvedValue([{ id: 5, status: "running", finished_at: null }]);
    await userEvent.click(screen.getByRole("button", { name: "Run rows now" }));

    expect(startRun).toHaveBeenCalledWith({});
    expect(await screen.findByRole("link", { name: "See the run" })).toHaveAttribute("href", "/runs/5");
    expect(screen.queryByRole("button", { name: "Run rows now" })).not.toBeInTheDocument();

    nothing({ ready: 1, ask: 1 });
    getRuns.mockResolvedValue([{ id: 5, status: "ok", finished_at: new Date().toISOString() }]);
    await waitFor(() => expect(screen.getByTitle(/^The email: /)).toHaveAttribute("srcdoc", expect.stringContaining("Lacking (2022)")), {
      timeout: 15_000,
    });
  });

  it("says no row has a schedule", async () => {
    nothing({ ready: 0, ask: 0 });
    show();
    expect(await screen.findByText(/No row has a schedule yet\./)).toBeVisible();
  });

  it.each([
    [{ ready: 1, ask: 0 }, "There is nothing for Alex to request yet, so the email leaves that part out."],
    [{ ready: 0, ask: 1 }, "Nothing in Alex’s rows is ready for the email yet, so it leaves that part out."],
  ])("names the part that is empty beside the one that is not", async (has, words) => {
    nothing(has);
    show({ "email.ready_count": 3 });
    expect(await screen.findByText(words)).toBeVisible();
    expect(screen.getByText("Films you might like")).toBeVisible();
  });

  it("offers no run while Find missing titles is off, since it would find nothing", async () => {
    nothing({ ready: 0, ask: 0 });
    show({ "requests.enabled": false });
    expect(await screen.findByRole("link", { name: "Turn on Find missing titles first" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Run rows now" })).not.toBeInTheDocument();
  });

  it("says so when the run cannot be started", async () => {
    nothing({ ready: 0, ask: 0 });
    startRun.mockRejectedValue(new ApiError(409, "Shortlist is paused."));
    show();
    await userEvent.click(await screen.findByRole("button", { name: "Run rows now" }));
    expect(await screen.findByText("Shortlist is paused.")).toBeVisible();
  });
});
