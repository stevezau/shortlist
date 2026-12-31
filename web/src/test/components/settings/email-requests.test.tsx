import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { EmailSection } from "@/components/settings/email-section";
import { RequestEmails } from "@/components/settings/request-emails";
import { searchSettings } from "@/components/settings/sections";
import type * as Api from "@/lib/api";
import type { EmailDraft, EmailRequestDraft, Settings } from "@/lib/types";

import { emailShows, withHtml } from "./email-preview-support";

const getEmailStatus = vi.fn();
const getEmailPreview = vi.fn();
const getRequestEmailPreview = vi.fn();
const sendRequestEmailDraft = vi.fn();
const getEmailTemplate = vi.fn();
const askEmailTemplate = vi.fn();
const putSettings = vi.fn();

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof Api>();
  return {
    ...actual,
    api: {
      getEmailStatus: () => getEmailStatus(),
      getEmailPreview: (userId: number, draft: EmailDraft) => getEmailPreview(userId, draft),
      getRequestEmailPreview: (userId: number, draft: EmailRequestDraft) => getRequestEmailPreview(userId, draft),
      sendRequestEmailDraft: (userId: number, draft: EmailRequestDraft) => sendRequestEmailDraft(userId, draft),
      getEmailTemplate: (look: unknown, email?: string) => getEmailTemplate(look, email),
      askEmailTemplate: (body: unknown) => askEmailTemplate(body),
      putSettings: (values: unknown) => putSettings(values),
      disconnectEmail: () => Promise.resolve({ ok: true, message: "" }),
      getPlans: () => Promise.resolve({ choices: [], plan: null, sign_in: null }),
    },
  };
});

const status = (connected_as: string | null = "movies@example.com") => ({
  watchlist_mode: "wait",
  safe_mode: false,
  default_sender_name: "Den",
  send_time: "06:00",
  addresses_read: true,
  provider: "other",
  connected_as,
  providers: [{ id: "other", name: "Other", how: "manual", password_url: null }],
  people: [
    { user_id: 1, name: "Alex", chosen: true, restricted: false, address: "a***@example.com" },
    { user_id: 2, name: "Sam", chosen: true, restricted: false, address: "s***@example.com" },
  ],
  image_version: null,
});

const READY = { "requests.enabled": true, "requests.watchlist_mode": "wait", "curator.provider": "openai" };
const STARTER = "<p>{{ headline }}</p>";

function requestEmail(draft: EmailRequestDraft) {
  const broken = draft.own.template_mode === "own" && Boolean(draft.own.template?.includes("BROKEN"));
  const email = withHtml({ subject: `The ${draft.email} email`, heading: "Alex, we got it", titles: [] });
  return {
    ...email,
    html: broken ? "" : email.html,
    standard_subject: `Standard ${draft.email} subject`,
    standard_heading: "Standard headline",
    standard_text: "Standard lines",
    standard_button: "Watch on Plex",
    stop_line_added: false,
    template_problem: broken ? { line: 2, message: "There is no “BROKEN”.", refused: true } : null,
  };
}

function show(settings: Settings = READY, extra?: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const tree = (values: Settings) => (
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/settings/requests#email"]}>
        <Routes>
          <Route
            path="/settings/:tab"
            element={
              <>
                <EmailSection settings={values} />
                {extra}
              </>
            }
          />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>
  );
  const view = render(tree(settings));
  return { change: (values: Settings) => view.rerender(tree(values)) };
}

const card = (name: "Picks" | "We got your request" | "Ready to watch") =>
  within(screen.getByRole("radiogroup", { name: "Which email" })).getByRole("radio", { name });
const choose = (name: Parameters<typeof card>[0]) => userEvent.click(card(name));
const press = (name: string) => userEvent.click(screen.getByRole("button", { name }));
const openTab = async (name: string) => userEvent.click(await screen.findByRole("tab", { name }));
const box = (name: string) => screen.getByRole<HTMLInputElement>("textbox", { name });
const asked = () => screen.getByRole("switch", { name: "Email people when we get their request" });
const loaded = () => screen.findByRole("tab", { name: "Sending" });

beforeEach(() => {
  getEmailStatus.mockReset().mockResolvedValue(status());
  getEmailPreview.mockReset().mockResolvedValue({
    ...withHtml({ subject: "1 film you might want", titles: [{ title: "Aftersun", year: 2022 }], ready: [] }),
    template_problem: null,
  });
  getRequestEmailPreview
    .mockReset()
    .mockImplementation((_id: number, draft: EmailRequestDraft) => Promise.resolve(requestEmail(draft)));
  sendRequestEmailDraft.mockReset().mockResolvedValue({ ok: true, message: "Sent to you." });
  getEmailTemplate.mockReset().mockImplementation((_look: unknown, email?: string) =>
    Promise.resolve({
      starter: STARTER,
      values: [
        { name: "headline", description: "The heading." },
        { name: email === "arrived" ? "ready" : "ask", description: "The titles." },
      ],
      title_values: [],
      versions: [],
    }),
  );
  askEmailTemplate.mockReset().mockResolvedValue({ template: "<p>new</p>", said: "Changed." });
  putSettings.mockReset().mockResolvedValue({});
});

describe("Settings, Requests, Email, the three emails", () => {
  it("offers the three, Picks first, each saying whether it is on", async () => {
    show({ ...READY, "email.on_ready": true });
    await loaded();

    expect(screen.getByText("Shortlist can send people three emails. Choose one to change it.")).toBeVisible();
    expect(card("Picks")).toBeChecked();
    const cards = within(screen.getByRole("radiogroup", { name: "Which email" })).getAllByRole("radio");
    expect(cards.map((radio) => radio.closest("label")!.textContent)).toEqual([
      "PicksOffA few titles they’d like",
      "We got your requestOffWhen their request comes in",
      "Ready to watchOnWhen that title is in Plex",
    ]);
  });

  it("shows the switch of the chosen email, with who it goes to", async () => {
    show();
    await loaded();
    await choose("We got your request");

    expect(screen.getByText("Goes to whoever added the title to their Plex Watchlist.")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Send now…" })).not.toBeInTheDocument();
    expect(screen.getAllByRole("tab").map((tab) => tab.textContent)).toEqual(["Words", "Look"]);
    await userEvent.click(asked());
    expect(card("We got your request").closest("label")).toHaveTextContent("On");
  });

  it("says it goes to the chosen people only when the picks email does", async () => {
    show({ ...READY, "email.audience": "chosen" });
    await loaded();
    await choose("Ready to watch");

    expect(
      screen.getByText(
        "Goes to whoever added the title, if you chose them under Picks, Sending. Each person gets at most one every 30 minutes.",
      ),
    ).toBeVisible();
  });

  it("cannot be switched on before Watchlist requests are, and says what to do", async () => {
    show({ "requests.enabled": true });
    await loaded();
    await choose("We got your request");

    expect(asked()).toBeDisabled();
    expect(screen.getByRole("link", { name: "First choose what happens under Watchlist requests" })).toBeVisible();
  });

  it("cannot be switched on without an account, which is connected at the top whichever email is chosen", async () => {
    getEmailStatus.mockResolvedValue(status(null));
    show();
    await loaded();
    await choose("We got your request");

    expect(asked()).toBeDisabled();
    // The hidden Picks part says it too.
    expect(screen.getAllByText("Connect an account first.").at(-1)).toBeVisible();
    expect(screen.getByRole("radiogroup", { name: "Send from" })).toBeVisible();
  });

  it("says which account all three are sent from, with a way to change it", async () => {
    show();
    await loaded();
    await choose("Ready to watch");

    expect(screen.getByText(/^Sending from movies@example.com/)).toBeVisible();
    await press("Change");
    expect(screen.getByRole("radiogroup", { name: "Send from" })).toBeVisible();
  });

  it("saves only the words that changed, under that email's keys", async () => {
    show();
    await loaded();
    await choose("Ready to watch");
    await userEvent.type(box("Subject"), "It is here");
    await userEvent.type(box("Button"), "Play");
    await press("Save email");

    expect(putSettings).toHaveBeenCalledWith({
      "email.arrived_subject": "It is here",
      "email.arrived_button": "Play",
    });
  });

  it("puts a name in the box last typed in", async () => {
    show();
    await loaded();
    await choose("We got your request");
    await userEvent.type(box("Headline"), "Hi ");
    await press("{title} the title");

    expect(box("Headline")).toHaveValue("Hi {title}");
    expect(box("Subject")).toHaveValue("");
  });

  it("shows the standard words in the empty boxes", async () => {
    show();
    await loaded();
    await choose("We got your request");

    await waitFor(() => expect(box("Subject")).toHaveAttribute("placeholder", "Standard asked subject"));
    expect(box("Headline")).toHaveAttribute("placeholder", "Standard headline");
    expect(box("What happens next")).toHaveAttribute("placeholder", "Standard lines");
    expect(screen.queryByRole("textbox", { name: "Button" })).not.toBeInTheDocument();
  });

  it("says where the Standard look is changed", async () => {
    show();
    await loaded();
    await choose("We got your request");
    await openTab("Look");

    expect(screen.getByRole("tabpanel", { name: "Look" })).toHaveTextContent(
      "To change the style, colours or image for all three emails, choose Picks above, then Look.",
    );
  });

  it("starts an own template from that email's starter, or from the picks template", async () => {
    show({ ...READY, "email.template": "<p>picks</p>" });
    await loaded();
    await choose("We got your request");
    await openTab("Look");
    await userEvent.click(screen.getByRole("radio", { name: "Own template" }));

    await waitFor(() => expect(box("HTML")).toHaveValue(STARTER));
    expect(getEmailTemplate).toHaveBeenCalledWith(expect.anything(), "asked");
    expect(screen.getByText("Saved for “We got your request” only")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Start from Standard" })).not.toBeInTheDocument();
    await press("Insert a value");
    expect(screen.getByRole("button", { name: /each title they asked for/ })).toBeVisible();
    expect(screen.queryByRole("button", { name: /each title ready to watch/ })).not.toBeInTheDocument();

    await press("Your picks template");
    expect(box("HTML")).toHaveValue("<p>picks</p>");
    await press("Versions");
    expect(screen.getByRole("list", { name: "Versions" })).toHaveTextContent("Before starting again");
  });

  it("tells the AI which email the change is for", async () => {
    show();
    await loaded();
    await choose("Ready to watch");
    await openTab("Look");
    await userEvent.click(screen.getByRole("radio", { name: "Own template" }));
    await waitFor(() => expect(box("HTML")).toHaveValue(STARTER));
    await press("A bigger poster");
    await press("Change with AI");

    expect(askEmailTemplate).toHaveBeenCalledWith({ template: STARTER, change: "A bigger poster", email: "arrived" });
    expect(screen.queryByRole("button", { name: "Your picks template" })).not.toBeInTheDocument();
  });

  it("holds the save for a mistake in another email's template", async () => {
    show();
    await loaded();
    await choose("We got your request");
    await openTab("Look");
    await userEvent.click(screen.getByRole("radio", { name: "Own template" }));
    await waitFor(() => expect(box("HTML")).toHaveValue(STARTER));
    await userEvent.click(box("HTML"));
    await userEvent.paste("BROKEN");
    await choose("Picks");

    expect(await screen.findByText("Fix the “We got your request” template before you save.")).toBeVisible();
    expect(screen.getByRole("button", { name: "Save email" })).toBeDisabled();

    await press("Discard");
    expect(screen.queryByRole("button", { name: "Save email" })).not.toBeInTheDocument();
  });

  it("changes a template nobody has edited as soon as the look changes under Picks", async () => {
    getEmailTemplate.mockImplementation((look: { style: string }) =>
      Promise.resolve({ starter: `<p>${look.style}</p>`, values: [], title_values: [], versions: [] }),
    );
    show({
      ...READY,
      "email.asked_template_mode": "own",
      "email.asked_template": "<p>light</p>",
      "email.arrived_template_mode": "own",
      "email.arrived_template": "<p>my own</p>",
    });
    await loaded();
    await openTab("Look");
    await waitFor(() => expect(getEmailTemplate).toHaveBeenCalledWith(expect.anything(), "asked"));
    await press("Dark");

    expect(await screen.findByText("2 changes not saved")).toBeVisible();
    await waitFor(() => expect(screen.getByRole("button", { name: "Save email" })).toBeEnabled());
    await press("Save email");
    expect(putSettings).toHaveBeenCalledWith({ "email.style": "dark", "email.asked_template": "<p>dark</p>" });
  });

  it("saves the words without a broken template left behind Standard, and keeps the template", async () => {
    show();
    await loaded();
    await choose("Ready to watch");
    await openTab("Look");
    await userEvent.click(screen.getByRole("radio", { name: "Own template" }));
    await waitFor(() => expect(box("HTML")).toHaveValue(STARTER));
    await userEvent.click(box("HTML"));
    await userEvent.paste("BROKEN");
    await userEvent.click(screen.getByRole("radio", { name: "Standard" }));
    await openTab("Words");
    await userEvent.type(box("Subject"), "Here it is");
    await press("Save email");

    expect(putSettings).toHaveBeenCalledWith({ "email.arrived_subject": "Here it is" });
    await waitFor(() => expect(screen.queryByRole("button", { name: "Save email" })).not.toBeInTheDocument());
    await openTab("Look");
    await userEvent.click(screen.getByRole("radio", { name: "Own template" }));
    expect(box("HTML")).toHaveValue(`${STARTER}BROKEN`);
    expect(await screen.findByText("Fix the “Ready to watch” template before you save.")).toBeVisible();
  });

  it("still has a template left behind Standard to save, once the owner goes back to it", async () => {
    show();
    await loaded();
    await choose("We got your request");
    await openTab("Look");
    await userEvent.click(screen.getByRole("radio", { name: "Own template" }));
    await waitFor(() => expect(box("HTML")).toHaveValue(STARTER));
    await userEvent.click(box("HTML"));
    await userEvent.paste("mine");
    await userEvent.click(screen.getByRole("radio", { name: "Standard" }));
    await openTab("Words");
    await userEvent.type(box("Subject"), "Got it");
    await press("Save email");
    await waitFor(() => expect(screen.queryByRole("button", { name: "Save email" })).not.toBeInTheDocument());

    await openTab("Look");
    await userEvent.click(screen.getByRole("radio", { name: "Own template" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Save email" })).toBeEnabled());
    await press("Save email");
    expect(putSettings).toHaveBeenLastCalledWith({
      "email.asked_template_mode": "own",
      "email.asked_template": `${STARTER}mine`,
    });
  });

  it("sends a test of the words not yet saved", async () => {
    show();
    await loaded();
    await choose("Ready to watch");
    await userEvent.type(box("Subject"), "Not saved");
    await userEvent.click(await screen.findByRole("button", { name: "Send this to me" }));

    expect(sendRequestEmailDraft).toHaveBeenCalledWith(
      1,
      expect.objectContaining({ email: "arrived", own: expect.objectContaining({ subject: "Not saved" }) }),
    );
    expect(await screen.findByText("Sent to you.")).toBeVisible();
    expect(putSettings).not.toHaveBeenCalled();
  });

  it("keeps typed words, the person and the width while the owner moves between emails", async () => {
    show();
    await loaded();
    await choose("We got your request");
    await userEvent.type(box("Subject"), "Kept");
    await openTab("Look");
    await userEvent.selectOptions(await screen.findByRole("combobox", { name: "Preview for" }), "2");
    await press("Phone");
    await choose("Ready to watch");

    expect(screen.getByRole("tab", { name: "Words" })).toHaveAttribute("aria-selected", "true");
    await emailShows("The arrived email");
    expect(screen.getByRole("combobox", { name: "Preview for" })).toHaveValue("2");
    expect(screen.getByRole("button", { name: "Phone" })).toHaveAttribute("aria-pressed", "true");

    await choose("We got your request");
    expect(screen.getByRole("tab", { name: "Look" })).toHaveAttribute("aria-selected", "true");
    await openTab("Words");
    expect(box("Subject")).toHaveValue("Kept");
  });

  it("follows a switch saved on the Row in Plex page", async () => {
    const view = show();
    await loaded();
    view.change({ ...READY, "email.on_request": true });
    await choose("We got your request");

    expect(asked()).toBeChecked();
    expect(screen.queryByRole("button", { name: "Save email" })).not.toBeInTheDocument();
  });

  it("takes such a switch without losing unsaved words, and leaves one pressed here since then", async () => {
    putSettings.mockImplementation((values: Settings) => Promise.resolve({ ...READY, ...values }));
    const view = show();
    await loaded();
    await choose("We got your request");
    await userEvent.type(box("Subject"), "Kept");
    view.change({ ...READY, "email.on_request": true });

    expect(asked()).toBeChecked();
    expect(box("Subject")).toHaveValue("Kept");
    expect(screen.getByText("1 change not saved")).toBeVisible();

    // Saved off from this page, then pressed again before the settings arrive.
    await userEvent.click(asked());
    await press("Save email");
    await waitFor(() => expect(screen.queryByRole("button", { name: "Save email" })).not.toBeInTheDocument());
    await userEvent.click(asked());
    view.change({ ...READY, "email.on_request": false, "email.asked_subject": "Kept" });
    expect(asked()).toBeChecked();
    expect(screen.getByText("1 change not saved")).toBeVisible();
  });

  it("shows every email off once the account is disconnected", async () => {
    show({ ...READY, "email.enabled": true, "email.on_request": true });
    await loaded();
    await choose("Ready to watch");
    await userEvent.click(screen.getByRole("switch", { name: "Email them when it’s ready to watch" }));
    await choose("Picks");
    await press("Change");
    await press("Disconnect");
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Disconnect" }));

    await waitFor(() => expect(card("We got your request").closest("label")).toHaveTextContent("Off"));
    for (const name of ["Picks", "Ready to watch"] as const) {
      expect(card(name).closest("label")).toHaveTextContent("Off");
    }
    expect(screen.queryByRole("button", { name: "Save email" })).not.toBeInTheDocument();
  });

  it("finds both request emails by name in the settings search", () => {
    for (const name of ["We got your request email", "Ready to watch email"]) {
      expect(searchSettings(name).map((entry) => entry.to)).toEqual(["/settings/requests#email"]);
    }
  });
});

describe("the request switches on the Row in Plex page", () => {
  it("show a later change made elsewhere once what was pressed is saved", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const tree = (on: boolean) => (
      <QueryClientProvider client={client}>
        <RequestEmails settings={{ "email.on_request": on }} account />
      </QueryClientProvider>
    );
    const view = render(tree(false));
    const toggle = () => screen.getByRole("switch", { name: "Email people when we get their request" });

    await userEvent.click(toggle());
    expect(toggle()).toBeChecked();
    view.rerender(tree(true));
    view.rerender(tree(false));

    expect(toggle()).not.toBeChecked();
  });
});
