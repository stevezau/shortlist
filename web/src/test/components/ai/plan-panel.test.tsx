import { useQuery } from "@tanstack/react-query";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { PlanPanel } from "@/components/ai/plan-panel";
import { api as realApi, ApiError } from "@/lib/api";
import type * as ApiModule from "@/lib/api";
import { queryKeys } from "@/lib/queries";
import type { Plan, PlanChoice, Plans, PlanSignIn } from "@/lib/types";
import { renderWithProviders } from "@/test/support/render-app";

const api = vi.hoisted(() => ({
  getPlans: vi.fn(),
  startPlanSignIn: vi.fn(),
  pastePlanCode: vi.fn(),
  cancelPlanSignIn: vi.fn(),
  savePlan: vi.fn(),
  getPlanModels: vi.fn(),
  testPlan: vi.fn(),
  signOutOfPlan: vi.fn(),
  getAsk: vi.fn(),
  getThemeCapabilities: vi.fn(),
  getAgentStatus: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => ({ ...(await importOriginal<typeof ApiModule>()), api }));

const choice = (id: string, title: string, download_mb: number, pastes_code: boolean, other_way_to = ""): PlanChoice => ({
  id,
  title,
  download_mb,
  pastes_code,
  other_way_to,
  available: true,
});
const CHOICES = [
  choice("chatgpt", "ChatGPT", 0, true, "codex"),
  choice("codex", "ChatGPT", 130, false),
  choice("claude", "Claude", 210, true),
  choice("copilot", "GitHub Copilot", 120, false),
];
const titleOf = (id: string) => CHOICES.find((one) => one.id === id)!.title;

const plan = (id: string, over: Partial<Plan> = {}): Plan => ({
  id,
  title: titleOf(id),
  connected: true,
  account: "",
  model: "",
  in_use: true,
  ...over,
});
const signIn = (id: string, phase: PlanSignIn["phase"], over: Partial<PlanSignIn> = {}): PlanSignIn => ({
  id,
  phase,
  percent: 0,
  url: "",
  code: "",
  message: "",
  ...over,
});
const plans = (over: Partial<Plans> = {}): Plans => ({ choices: CHOICES, plan: null, sign_in: null, ...over });

const CALLBACK = "http://127.0.0.1:47899/auth/callback";
const CHATGPT_URL = `https://auth.openai.com/authorize?redirect_uri=${encodeURIComponent(CALLBACK)}&state=abc`;
const ADDRESS = `${CALLBACK}?code=xyz&state=abc`;
const PAGE = "https://example.test/sign-in";

/** What the server says from now on. */
const serve = (over: Partial<Plans> = {}) => api.getPlans.mockResolvedValue(plans(over));

const waiting = (id: string, over: Partial<PlanSignIn> = {}) =>
  signIn(id, "waiting", { url: id === "chatgpt" ? CHATGPT_URL : PAGE, ...over });

const picker = () => screen.findByRole("group", { name: "Which plan do you have?" });
const pick = async (user: ReturnType<typeof userEvent.setup>, title: string) =>
  user.click(within(await picker()).getByRole("button", { name: title }));

beforeEach(() => {
  vi.resetAllMocks();
  serve();
  api.getPlanModels.mockResolvedValue([{ id: "model-a", name: "Model A" }]);
  api.cancelPlanSignIn.mockResolvedValue(undefined);
});
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("PlanPanel: choosing a plan", () => {
  it("offers three plans, starting none and naming no company until one is picked", async () => {
    renderWithProviders(<PlanPanel />);

    const buttons = within(await picker()).getAllByRole("button");
    expect(buttons.map((button) => button.textContent)).toEqual(["ChatGPT", "Claude", "GitHub Copilot"]);
    for (const button of buttons) expect(button).toHaveAttribute("aria-pressed", "false");
    expect(screen.queryByRole("button", { name: /^Continue with/ })).not.toBeInTheDocument();
    expect(screen.queryByText(/gets titles/)).not.toBeInTheDocument();
    expect(api.startPlanSignIn).not.toHaveBeenCalled();
  });

  it.each([
    ["ChatGPT", "OpenAI", null, "Downloads Codex, OpenAI’s own program, first (130 MB)."],
    ["Claude", "Anthropic", /Anthropic hasn’t approved using a Claude plan/, "Downloads Claude Code first (210 MB)."],
    ["GitHub Copilot", "GitHub", /Copilot plans include Claude, GPT and Gemini/, "Downloads Copilot CLI first (120 MB)."],
  ])("says what picking %s means before anything starts", async (title, company, note, download) => {
    const user = userEvent.setup();
    renderWithProviders(<PlanPanel />);

    await pick(user, title);

    expect(screen.getByRole("button", { name: `Continue with ${title}` })).toBeInTheDocument();
    expect(screen.getByText(new RegExp(`^${company} gets titles, plots and your requests, how many people watched a title`))).toBeInTheDocument();
    // Signing in is the consent, so what it covers is said first.
    expect(screen.getByText(/^Shortlist will use your plan for all its AI except poster images, including lists for each person/)).toBeInTheDocument();
    if (note) expect(screen.getByText(note)).toBeInTheDocument();
    if (download) expect(screen.getByText(download)).toBeInTheDocument();
    else expect(screen.queryByText(/^Downloads /)).not.toBeInTheDocument();
    expect(api.startPlanSignIn).not.toHaveBeenCalled();
  });

  it("disables a plan with no program for this server, and says why", async () => {
    const user = userEvent.setup();
    serve({ choices: CHOICES.map((one) => (one.id === "copilot" ? { ...one, available: false } : one)) });
    renderWithProviders(<PlanPanel />);

    const copilot = within(await picker()).getByRole("button", { name: "GitHub Copilot" });
    expect(copilot).toHaveAttribute("aria-disabled", "true");
    expect(copilot).toHaveAccessibleDescription("GitHub Copilot has no program for this kind of server.");
    await user.click(copilot);
    expect(screen.queryByRole("button", { name: "Continue with GitHub Copilot" })).not.toBeInTheDocument();
  });

  it("starts the picked plan's sign-in and tells the caller", async () => {
    const user = userEvent.setup();
    const onBegin = vi.fn();
    api.startPlanSignIn.mockImplementation(async () => {
      serve({ sign_in: signIn("claude", "opening") });
      return signIn("claude", "opening");
    });
    renderWithProviders(<PlanPanel onBegin={onBegin} />);

    await pick(user, "Claude");
    await user.click(screen.getByRole("button", { name: "Continue with Claude" }));

    expect(await screen.findByText("Opening the sign-in")).toBeInTheDocument();
    expect(api.startPlanSignIn.mock.calls[0]?.[0]).toBe("claude");
    expect(onBegin).toHaveBeenCalled();
  });
});

describe("PlanPanel: a sign-in under way", () => {
  it("shows the download with its percent", async () => {
    serve({ sign_in: signIn("claude", "downloading", { percent: 40 }) });
    renderWithProviders(<PlanPanel />);

    expect(await screen.findByText("Downloading Claude Code, 40%")).toBeInTheDocument();
    expect(screen.getByRole("progressbar", { name: "Downloading Claude Code" })).toHaveAttribute("aria-valuenow", "40");
  });

  it("shows the download without a percent before there is one", async () => {
    serve({ sign_in: signIn("copilot", "downloading") });
    renderWithProviders(<PlanPanel />);

    expect(await screen.findByText(/^Downloading Copilot CLI$/)).toBeInTheDocument();
    expect(screen.getByRole("progressbar", { name: "Downloading Copilot CLI" })).not.toHaveAttribute("aria-valuenow");
  });

  it.each([
    ["claude", "Claude"],
  ])("asks for the code %s shows to be pasted", async (id, site) => {
    serve({ sign_in: waiting(id) });
    renderWithProviders(<PlanPanel />);

    expect(await screen.findByRole("textbox", { name: "Paste the code here." })).toBeInTheDocument();
    expect(screen.getByText(`Sign in to ${site} and allow access.`)).toBeInTheDocument();
    const link = screen.getByRole("link", { name: `Open ${site}` });
    expect(link).toHaveAttribute("href", PAGE);
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noreferrer");
  });

  it.each([
    ["codex", "ChatGPT"],
    ["copilot", "GitHub"],
  ])("gives the code to enter for %s, with nothing to paste back", async (id, site) => {
    const user = userEvent.setup();
    serve({ sign_in: waiting(id, { code: "WXYZ-1234" }) });
    renderWithProviders(<PlanPanel />);

    expect(await screen.findByText("WXYZ-1234")).toBeInTheDocument();
    const link = screen.getByRole("link", { name: `Open ${site}` });
    expect(link).toHaveAttribute("href", PAGE);
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noreferrer");
    expect(screen.getByRole("status")).toHaveTextContent(`Waiting for you to finish on ${site}`);
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Copy" }));
    expect(await navigator.clipboard.readText()).toBe("WXYZ-1234");
  });

  it.each(["checking", "done"] as const)("says it is checking while the sign-in is %s and no plan is read", async (phase) => {
    serve({ sign_in: signIn("claude", phase) });
    renderWithProviders(<PlanPanel />);

    expect(await screen.findByText("Checking it works")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Cancel" })).not.toBeInTheDocument();
  });

  it("shows why it failed and starts again", async () => {
    const user = userEvent.setup();
    serve({ sign_in: signIn("claude", "failed", { message: "Claude refused that code." }) });
    api.startPlanSignIn.mockResolvedValue(signIn("claude", "opening"));
    renderWithProviders(<PlanPanel />);

    expect(await screen.findByRole("alert")).toHaveTextContent("Claude refused that code.");
    await user.click(screen.getByRole("button", { name: "Start again" }));

    expect(api.startPlanSignIn.mock.calls[0]?.[0]).toBe("claude");
  });

  it.each([
    ["downloading", signIn("claude", "downloading", { percent: 5 })],
    ["opening", signIn("claude", "opening")],
    ["waiting for a pasted code", waiting("claude")],
    ["waiting for an entered code", waiting("copilot", { code: "AB-12" })],
    ["waiting on ChatGPT", waiting("chatgpt")],
  ])("cancels while %s", async (_, underWay) => {
    const user = userEvent.setup();
    serve({ sign_in: underWay });
    renderWithProviders(<PlanPanel />);

    await user.click(await screen.findByRole("button", { name: "Cancel" }));

    expect(api.cancelPlanSignIn).toHaveBeenCalledOnce();
    await waitFor(() => expect(screen.queryByRole("button", { name: "Cancel" })).not.toBeInTheDocument());
    for (const button of within(await picker()).getAllByRole("button")) {
      expect(button).toHaveAttribute("aria-pressed", "false");
    }
  });

  it.each([
    ["claude", "a1b2#c3"],
  ])("sends a whole %s code as soon as it is pasted", async (id, code) => {
    const user = userEvent.setup();
    serve({ sign_in: waiting(id) });
    api.pastePlanCode.mockImplementation(async () => {
      serve({ sign_in: signIn(id, "checking") });
      return signIn(id, "checking");
    });
    renderWithProviders(<PlanPanel />);

    await user.click(await screen.findByRole("textbox"));
    await user.paste(`${code}\n`);

    expect(await screen.findByText("Checking it works")).toBeInTheDocument();
    expect(api.pastePlanCode.mock.calls[0]?.[0]).toBe(code);
  });

  it("leaves pasted text with a space in it for the owner to look at", async () => {
    const user = userEvent.setup();
    serve({ sign_in: waiting("claude") });
    renderWithProviders(<PlanPanel />);

    await user.click(await screen.findByRole("textbox"));
    await user.paste("copy this code");

    expect(screen.getByRole("textbox")).toHaveValue("copy this code");
    expect(api.pastePlanCode).not.toHaveBeenCalled();
  });

  it("shows the server's sentence for a refused paste and keeps the box", async () => {
    const user = userEvent.setup();
    serve({ sign_in: waiting("claude") });
    api.pastePlanCode.mockRejectedValue(new ApiError(422, "That code is for another sign-in."));
    renderWithProviders(<PlanPanel />);

    await user.click(await screen.findByRole("textbox"));
    await user.paste("abc123");

    expect(await screen.findByRole("alert")).toHaveTextContent("That code is for another sign-in.");
    expect(screen.getByRole("textbox")).toHaveValue("abc123");
  });
});

describe("PlanPanel: ChatGPT's two ways to sign in", () => {
  it("starts with the code, and says which switch to turn on first", async () => {
    const user = userEvent.setup();
    api.startPlanSignIn.mockImplementation(async (id: string) => {
      serve({ sign_in: waiting(id, { code: "WXYZ-98765" }) });
      return waiting(id);
    });
    renderWithProviders(<PlanPanel />);

    await pick(user, "ChatGPT");
    await user.click(screen.getByRole("button", { name: "Continue with ChatGPT" }));

    expect(await screen.findByText("WXYZ-98765")).toBeInTheDocument();
    expect(api.startPlanSignIn.mock.calls[0]?.[0]).toBe("codex");
    const steps = screen.getAllByRole("listitem");
    expect(steps[0]).toHaveTextContent(/Turn on “Enable device code sign-in for Codex”/);
    expect(within(steps[0]!).getByRole("link", { name: "Open security settings" })).toHaveAttribute(
      "href",
      "https://chatgpt.com/#settings/Security",
    );
    expect(steps[2]).toHaveTextContent("It asks about Codex, the program Shortlist signs in with.");
  });

  it.each([
    ["not started", null],
    ["downloading", signIn("codex", "downloading", { percent: 5 })],
    ["opening", signIn("codex", "opening")],
    ["waiting", waiting("codex", { code: "WXYZ-98765" })],
    ["failed", signIn("codex", "failed", { message: "ChatGPT said no." })],
  ])("offers the other way while the code sign-in is %s", async (_, underWay) => {
    const user = userEvent.setup();
    serve({ sign_in: underWay });
    api.startPlanSignIn.mockImplementation(async (id: string) => {
      serve({ sign_in: waiting(id) });
      return waiting(id);
    });
    renderWithProviders(<PlanPanel />);
    if (!underWay) await pick(user, "ChatGPT");

    await user.click(await screen.findByRole("button", { name: /^Sign in another way/ }));

    expect(await screen.findByRole("textbox", { name: /Paste the address here/ })).toBeInTheDocument();
    expect(api.startPlanSignIn.mock.calls[0]?.[0]).toBe("chatgpt");
    expect(within(await picker()).getByRole("button", { name: "ChatGPT" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByRole("button", { name: /^Sign in another way/ })).not.toBeInTheDocument();
  });

  it("offers no other way for a plan that has one way", async () => {
    serve({ sign_in: waiting("copilot", { code: "WXYZ-1234" }) });
    renderWithProviders(<PlanPanel />);

    await screen.findByText("WXYZ-1234");
    expect(screen.queryByRole("button", { name: /^Sign in another way/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Open security settings" })).not.toBeInTheDocument();
  });

  it("signs in again with the code when the other way has ended", async () => {
    const user = userEvent.setup();
    serve({ plan: plan("chatgpt", { connected: false }) });
    api.startPlanSignIn.mockResolvedValue(signIn("codex", "opening"));
    renderWithProviders(<PlanPanel />);

    await user.click(await screen.findByRole("button", { name: "Continue with ChatGPT" }));

    expect(api.startPlanSignIn.mock.calls[0]?.[0]).toBe("codex");
    expect(screen.queryByText(/^This replaces/)).not.toBeInTheDocument();
  });

  it("offers only the other plans while ChatGPT is connected the other way", async () => {
    const user = userEvent.setup();
    serve({ plan: plan("chatgpt") });
    renderWithProviders(<PlanPanel />);

    await user.click(await screen.findByRole("button", { name: "Change plan" }));

    expect(within(await picker()).queryByRole("button", { name: "ChatGPT" })).not.toBeInTheDocument();
  });
});

describe("PlanPanel: pasting ChatGPT's address back", () => {
  beforeEach(() => {
    serve({ sign_in: waiting("chatgpt") });
    api.pastePlanCode.mockResolvedValue(signIn("chatgpt", "checking"));
  });

  const box = () => screen.findByRole("textbox", { name: "Paste the address here within 10 minutes." });

  it("says its three steps, and what the sign-in ends on, before ChatGPT is opened", async () => {
    const open = vi.spyOn(window, "open").mockReturnValue(null);
    renderWithProviders(<PlanPanel />);

    expect(await box()).toHaveAttribute("placeholder", `${CALLBACK}?code=…`);
    expect(screen.getAllByRole("listitem")).toHaveLength(3);
    expect(screen.getByText("Sign in to ChatGPT and allow Shortlist.")).toBeInTheDocument();
    expect(screen.getByText(/You land on a page that can’t load/)).toBeVisible();
    expect(screen.getByRole("link", { name: "Open ChatGPT" })).toHaveAttribute("href", CHATGPT_URL);
    expect(open).not.toHaveBeenCalled();
  });

  it("sends the address as soon as it is pasted", async () => {
    const user = userEvent.setup();
    renderWithProviders(<PlanPanel />);

    await user.click(await box());
    await user.paste(`${ADDRESS}\n`);

    await waitFor(() => expect(api.pastePlanCode.mock.calls[0]?.[0]).toBe(ADDRESS));
  });

  it("sends an address that was typed only when Finish sign-in is pressed", async () => {
    const user = userEvent.setup();
    renderWithProviders(<PlanPanel />);

    await user.type(await box(), ADDRESS);
    expect(api.pastePlanCode).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Finish sign-in" }));

    await waitFor(() => expect(api.pastePlanCode.mock.calls[0]?.[0]).toBe(ADDRESS));
  });

  it("leaves anything that isn't the callback address unsent", async () => {
    const user = userEvent.setup();
    renderWithProviders(<PlanPanel />);

    await user.click(await box());
    await user.paste("https://chatgpt.com/");

    expect(screen.getByRole("textbox")).toHaveValue("https://chatgpt.com/");
    expect(api.pastePlanCode).not.toHaveBeenCalled();
  });

  it("sends the address once, however often it is pasted", async () => {
    const user = userEvent.setup();
    api.pastePlanCode.mockReturnValue(new Promise(() => undefined));
    renderWithProviders(<PlanPanel />);

    await user.click(await box());
    await user.paste(ADDRESS);
    await waitFor(() => expect(screen.getByRole("button", { name: "Finish sign-in" })).toBeDisabled());
    await user.paste(ADDRESS);

    expect(api.pastePlanCode).toHaveBeenCalledTimes(1);
  });

  it("puts the cursor in the box when the owner comes back from ChatGPT, and only then", async () => {
    const user = userEvent.setup();
    renderWithProviders(<PlanPanel />);
    const field = await box();

    act(() => void window.dispatchEvent(new Event("focus")));
    expect(field).not.toHaveFocus();

    await user.click(screen.getByRole("link", { name: "Open ChatGPT" }));
    act(() => void window.dispatchEvent(new Event("focus")));
    expect(field).toHaveFocus();

    act(() => field.blur());
    act(() => void window.dispatchEvent(new Event("focus")));
    expect(field).not.toHaveFocus();
  });

  it("leaves the cursor alone when the owner is typing somewhere else", async () => {
    const user = userEvent.setup();
    renderWithProviders(<PlanPanel />);
    const other = document.body.appendChild(document.createElement("input"));

    await user.click(await screen.findByRole("link", { name: "Open ChatGPT" }));
    act(() => other.focus());
    act(() => void window.dispatchEvent(new Event("focus")));

    expect(other).toHaveFocus();
    other.remove();
  });

  it("forgets the trip to ChatGPT when the owner starts again", async () => {
    const user = userEvent.setup();
    api.startPlanSignIn.mockResolvedValue(waiting("chatgpt"));
    renderWithProviders(<PlanPanel />);

    await user.click(await screen.findByRole("link", { name: "Open ChatGPT" }));
    await user.click(screen.getByRole("button", { name: "Start again" }));
    const field = await box();
    act(() => void window.dispatchEvent(new Event("focus")));

    expect(api.startPlanSignIn.mock.calls[0]?.[0]).toBe("chatgpt");
    expect(field).not.toHaveFocus();
  });
});

describe("PlanPanel: following a sign-in", () => {
  // The extra millisecond lets the query tell the page what it read.
  const tick = async (ms: number) => {
    await act(() => vi.advanceTimersByTimeAsync(ms));
    await act(() => vi.advanceTimersByTimeAsync(1));
  };

  it("reads the plans again and again while one is under way, and stops when it ends", async () => {
    vi.useFakeTimers();
    serve({ sign_in: signIn("claude", "opening") });
    renderWithProviders(<PlanPanel />);
    await tick(0);
    expect(api.getPlans).toHaveBeenCalledTimes(1);

    await tick(1_500);
    expect(api.getPlans).toHaveBeenCalledTimes(2);
    serve({ sign_in: signIn("claude", "failed", { message: "No." }) });
    await tick(1_500);
    expect(screen.getByRole("alert")).toHaveTextContent("No.");

    const reads = api.getPlans.mock.calls.length;
    await tick(15_000);
    expect(api.getPlans).toHaveBeenCalledTimes(reads);
  });

  it("doesn't poll when nothing is under way", async () => {
    vi.useFakeTimers();
    renderWithProviders(<PlanPanel />);
    await tick(0);
    await tick(15_000);

    expect(api.getPlans).toHaveBeenCalledTimes(1);
  });

  it("reads again what the AI can do, once, when a sign-in finishes", async () => {
    function Watchers() {
      useQuery({ queryKey: queryKeys.themeCapabilities, queryFn: realApi.getThemeCapabilities });
      useQuery({ queryKey: queryKeys.ask, queryFn: realApi.getAsk });
      useQuery({ queryKey: queryKeys.agentStatus, queryFn: realApi.getAgentStatus });
      return null;
    }
    const reads = [api.getThemeCapabilities, api.getAsk, api.getAgentStatus];
    for (const read of reads) read.mockResolvedValue({});
    serve({ sign_in: waiting("claude") });
    const { client } = renderWithProviders(
      <>
        <Watchers />
        <PlanPanel />
      </>,
    );
    await screen.findByRole("textbox");
    await waitFor(() => expect(client.isFetching()).toBe(0));
    for (const read of reads) expect(read).toHaveBeenCalledTimes(1);

    const done = { plan: plan("claude"), sign_in: signIn("claude", "done") };
    serve(done);
    act(() => void client.setQueryData(queryKeys.plans, plans(done)));

    await waitFor(() => {
      for (const read of reads) expect(read).toHaveBeenCalledTimes(2);
    });
    await waitFor(() => expect(client.isFetching()).toBe(0));
    for (const read of reads) expect(read).toHaveBeenCalledTimes(2);
  });
});

describe("PlanPanel: signed in", () => {
  const modelBox = () => screen.findByRole("combobox", { name: "Model" });

  it("shows whose it is and offers no sign-in", async () => {
    serve({ plan: plan("claude", { account: "sarah@example.com" }) });
    renderWithProviders(<PlanPanel />);

    expect(await screen.findByText("sarah@example.com")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Sign out" })).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Which plan do you have?" })).not.toBeInTheDocument();
  });

  it("reads a blank model as the sensible default, and saves a picked one", async () => {
    const user = userEvent.setup();
    serve({ plan: plan("claude") });
    api.savePlan.mockResolvedValue(plans({ plan: plan("claude", { model: "model-a" }) }));
    renderWithProviders(<PlanPanel />);

    expect(await modelBox()).toHaveDisplayValue("Sensible default");
    await screen.findByRole("option", { name: "Model A" });
    await user.selectOptions(screen.getByRole("combobox"), "model-a");

    expect(api.savePlan.mock.calls[0]?.[0]).toEqual({ model: "model-a" });
  });

  it("still shows a saved model the list doesn't have", async () => {
    serve({ plan: plan("claude", { model: "retired-model" }) });
    renderWithProviders(<PlanPanel />);

    await screen.findByRole("option", { name: "Model A" });
    expect(screen.getByRole("combobox", { name: "Model" })).toHaveDisplayValue("retired-model");
  });

  it.each([
    [{ ok: true, message: "Claude answered." }],
    [{ ok: false, message: "Claude is out of credit." }],
  ])("shows how the test went: %o", async (result) => {
    const user = userEvent.setup();
    serve({ plan: plan("claude") });
    api.testPlan.mockResolvedValue(result);
    renderWithProviders(<PlanPanel />);

    await user.click(await screen.findByRole("button", { name: "Test" }));

    expect(await screen.findByText(result.message)).toBeInTheDocument();
    expect(screen.queryByRole("alert") !== null).toBe(!result.ok);
  });

  it("forgets how the test went once another model is picked", async () => {
    const user = userEvent.setup();
    serve({ plan: plan("claude") });
    api.testPlan.mockResolvedValue({ ok: true, message: "Claude answered." });
    api.savePlan.mockResolvedValue(plans({ plan: plan("claude", { model: "model-a" }) }));
    renderWithProviders(<PlanPanel />);
    await user.click(await screen.findByRole("button", { name: "Test" }));
    await screen.findByText("Claude answered.");

    await user.selectOptions(await modelBox(), "model-a");

    expect(screen.queryByText("Claude answered.")).not.toBeInTheDocument();
  });

  it("offers a plan that isn't in use, and takes it on with one press", async () => {
    const user = userEvent.setup();
    serve({ plan: plan("claude", { in_use: false }) });
    api.savePlan.mockResolvedValue(plans({ plan: plan("claude") }));
    renderWithProviders(<PlanPanel replaces="OpenAI" />);

    expect(await screen.findByText("You’re signed in to Claude.")).toBeInTheDocument();
    expect(screen.getByText("This replaces OpenAI.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Sign out" })).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Which plan do you have?" })).not.toBeInTheDocument();
    expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
    api.getPlans.mockReturnValue(new Promise(() => undefined));

    await user.click(screen.getByRole("button", { name: "Use this plan" }));

    expect(api.savePlan.mock.calls[0]?.[0]).toEqual({ use: true });
    expect(await screen.findByRole("combobox", { name: "Model" })).toBeInTheDocument();
  });

  it("says why a plan whose sign-in ended couldn't be taken on", async () => {
    const user = userEvent.setup();
    serve({ plan: plan("claude", { in_use: false }) });
    api.savePlan.mockRejectedValue(new ApiError(409, "Claude signed you out. Sign in again."));
    renderWithProviders(<PlanPanel />);

    await user.click(await screen.findByRole("button", { name: "Use this plan" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Claude signed you out. Sign in again.");
  });

  it("says that signing in to a plan replaces the AI in use", async () => {
    const user = userEvent.setup();
    renderWithProviders(<PlanPanel view="sign-in" replaces="OpenAI" />);

    await pick(user, "Claude");

    expect(screen.getByText("This replaces OpenAI.")).toBeInTheDocument();
  });

  it.each([
    ["codex", "https://chatgpt.com/settings/usage"],
    ["chatgpt", "https://chatgpt.com/settings/usage"],
    ["claude", "https://claude.ai/settings/usage"],
    ["copilot", "https://github.com/settings/copilot"],
  ])("links to %s's usage", async (id, href) => {
    serve({ plan: plan(id) });
    renderWithProviders(<PlanPanel />);

    await screen.findByRole("button", { name: "Sign out" });
    const link = screen.queryByRole("link", { name: "Manage usage" });
    expect(link?.getAttribute("href") ?? null).toBe(href);
  });

  it("says the plan is in use after a sign-in, until Got it is pressed", async () => {
    const user = userEvent.setup();
    serve({ plan: plan("claude"), sign_in: signIn("claude", "done", { message: "Claude is busy just now." }) });
    renderWithProviders(<PlanPanel />);

    expect(await screen.findByText("You’re using your Claude plan.")).toBeInTheDocument();
    expect(screen.getByText("Claude is busy just now.")).toBeInTheDocument();
    expect(screen.queryByText("Checking it works")).not.toBeInTheDocument();
    serve({ plan: plan("claude") });
    await user.click(screen.getByRole("button", { name: "Got it" }));

    await waitFor(() => expect(screen.queryByText("You’re using your Claude plan.")).not.toBeInTheDocument());
    expect(api.cancelPlanSignIn).toHaveBeenCalledOnce();
  });

  it("opens and closes Change plan with the other four, and says what one replaces", async () => {
    const user = userEvent.setup();
    serve({ plan: plan("claude"), sign_in: signIn("claude", "done") });
    renderWithProviders(<PlanPanel />);
    const change = await screen.findByRole("button", { name: "Change plan" });
    expect(change).toHaveAttribute("aria-expanded", "false");

    await user.click(change);

    expect(change).toHaveAttribute("aria-expanded", "true");
    const offered = within(await picker()).getAllByRole("button");
    expect(offered.map((button) => button.textContent)).toEqual(["ChatGPT", "GitHub Copilot"]);
    expect(screen.queryByText("Checking it works")).not.toBeInTheDocument();
    await pick(user, "GitHub Copilot");
    expect(screen.getByText("This replaces Claude plan.")).toBeInTheDocument();

    await user.click(change);
    expect(screen.queryByRole("group", { name: "Which plan do you have?" })).not.toBeInTheDocument();
  });

  it("goes back to the plan in use when a failed change is cancelled", async () => {
    const user = userEvent.setup();
    serve({ plan: plan("claude"), sign_in: signIn("copilot", "failed", { message: "Copilot said no." }) });
    renderWithProviders(<PlanPanel />);
    expect(await screen.findByText("Copilot said no.")).toBeInTheDocument();
    // Cancel is what closes it.
    expect(screen.queryByRole("button", { name: "Change plan" })).not.toBeInTheDocument();

    serve({ plan: plan("claude") });
    await user.click(screen.getByRole("button", { name: "Cancel" }));

    await waitFor(() => expect(screen.queryByText("Copilot said no.")).not.toBeInTheDocument());
    expect(api.cancelPlanSignIn).toHaveBeenCalledOnce();
    expect(screen.queryByRole("group", { name: "Which plan do you have?" })).not.toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "Model" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Change plan" })).toHaveAttribute("aria-expanded", "false");
  });

  it("closes Change plan by itself once another plan is connected", async () => {
    const user = userEvent.setup();
    serve({ plan: plan("claude") });
    const { client } = renderWithProviders(<PlanPanel />);
    await user.click(await screen.findByRole("button", { name: "Change plan" }));
    await picker();

    const next = { plan: plan("copilot"), sign_in: signIn("copilot", "done") };
    serve(next);
    act(() => void client.setQueryData(queryKeys.plans, plans(next)));

    expect(await screen.findByText("You’re using your GitHub Copilot plan.")).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Which plan do you have?" })).not.toBeInTheDocument();
  });

  it.each([
    ["no sign-in left over", null],
    ["the old finished sign-in still there", signIn("claude", "done")],
  ])("asks to sign in again when the company ended it, with %s", async (_, old) => {
    serve({ plan: plan("claude", { connected: false }), sign_in: old });
    renderWithProviders(<PlanPanel />);

    expect(await screen.findByRole("alert")).toHaveTextContent("Claude signed you out, so AI features have stopped.");
    expect(screen.getByRole("button", { name: "Sign out of Claude" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Continue with Claude" })).toBeInTheDocument();
    expect(screen.queryByText("Checking it works")).not.toBeInTheDocument();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
  });

  it.each([true, false])("signs out, and says so when the company didn't confirm it (revoked: %s)", async (revoked) => {
    const user = userEvent.setup();
    serve({ plan: plan("copilot") });
    api.signOutOfPlan.mockImplementation(async () => {
      serve();
      return { revoked };
    });
    renderWithProviders(<PlanPanel />);

    await user.click(await screen.findByRole("button", { name: "Sign out" }));

    expect(await picker()).toBeInTheDocument();
    expect(api.signOutOfPlan).toHaveBeenCalledOnce();
    const warning = "You’re signed out here, but GitHub may still list the sign-in. You can remove it in your GitHub account settings.";
    if (revoked) expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    else expect(screen.getByRole("alert")).toHaveTextContent(warning);
  });

  it("says why the plans couldn't be read, and tries again", async () => {
    const user = userEvent.setup();
    api.getPlans.mockRejectedValueOnce(new ApiError(500, "The database is busy."));
    renderWithProviders(<PlanPanel />);

    expect(await screen.findByRole("alert")).toHaveTextContent("The database is busy.");
    await user.click(screen.getByRole("button", { name: "Try again" }));

    expect(await picker()).toBeInTheDocument();
  });
});
