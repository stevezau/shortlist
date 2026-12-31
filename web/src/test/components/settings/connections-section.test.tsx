import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ConnectionsSection } from "@/components/settings/connections-section";
import type * as ApiModule from "@/lib/api";
import { findProvider } from "@/lib/providers";
import { queryKeys } from "@/lib/queries";
import type { Settings } from "@/lib/types";

const { putSettings, resetSettings, testConnection, getRuns, getCuratorModels, finishOpenRouter, plans } = vi.hoisted(() => ({
  plans: {
    getPlans: vi.fn(),
    testPlan: vi.fn(),
    signOutOfPlan: vi.fn(),
    startPlanSignIn: vi.fn(),
    getPlanModels: vi.fn(),
    savePlan: vi.fn(),
  },
  getCuratorModels: vi.fn((_body: unknown) => Promise.resolve({ provider: "openai_compatible", models: [] as string[] })),
  finishOpenRouter: vi.fn((_code: string) => Promise.resolve({ ok: true, message: "ok" })),
  resetSettings: vi.fn((_keys: string[]) => Promise.resolve({} as Settings)),
  putSettings: vi.fn((v: Settings) => Promise.resolve(v)),
  testConnection: vi.fn((_service: string, _values?: Settings) =>
    Promise.resolve({ ok: true, message: "ok" }),
  ),
  getRuns: vi.fn(() => Promise.resolve([] as unknown[])),
}));

vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof ApiModule>()),
  api: {
    putSettings: (v: Settings) => putSettings(v),
    resetSettings: (keys: string[]) => resetSettings(keys),
    testConnection: (service: string, values?: Settings) =>
      values ? testConnection(service, values) : testConnection(service),
    getRuns: () => getRuns(),
    getCuratorModels: (body: unknown) => getCuratorModels(body),
    startOpenRouterSignIn: () => Promise.resolve({ url: "https://openrouter.ai/auth" }),
    finishOpenRouterSignIn: (code: string) => finishOpenRouter(code),
    ...plans,
  },
}));

const CHOICES = [["claude", "Claude"], ["copilot", "GitHub Copilot"]].map(([id, title]) => ({
  id,
  title,
  available: true,
  download_mb: 0,
  pastes_code: true,
  other_way_to: "",
}));
const signedIn = (in_use: boolean) => ({
  choices: CHOICES,
  plan: { id: "claude", title: "Claude", connected: true, account: "sarah@example.com", model: "", in_use },
  sign_in: null,
});
const signIn = (phase: string) => ({ id: "claude", phase, percent: 0, url: "", code: "", message: "" });
const NAMES = ["API key", "OpenRouter", "AI plan", "Your own server"];
const aiCard = () => within(screen.getByTestId("connection-llm"));
const picker = () => within(aiCard().getByRole("group", { name: "Which AI to connect" }));
const choose = (name: string) => userEvent.click(picker().getByRole("radio", { name }));
const provider = (name: string) => userEvent.click(aiCard().getByRole("button", { name }));
const keyBox = (name = "Claude") => aiCard().getByLabelText(`${name} API key`);
const saveAndTest = () => userEvent.click(aiCard().getByRole("button", { name: "Save & test" }));
const openAi = { "curator.provider": "openai", "curator.api_key": "•••••" };
const change = () => userEvent.click(aiCard().getByRole("button", { name: "Change" }));

function renderSection(settings: Settings) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const ui = (s: Settings) => (
    <MemoryRouter>
      <QueryClientProvider client={client}>
        <ConnectionsSection settings={s} />
      </QueryClientProvider>
    </MemoryRouter>
  );
  const { rerender } = render(ui(settings));
  // The settings page re-renders its children when the settings query refreshes after a save; a
  // test that never does that can't see anything a card derives from freshly-saved settings.
  return { client, refresh: (next: Settings) => rerender(ui(next)) };
}

describe("ConnectionsSection", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  beforeEach(() => {
    putSettings.mockClear();
    resetSettings.mockClear();
    testConnection.mockClear();
    getRuns.mockClear();
    getRuns.mockResolvedValue([]);
    plans.getPlans.mockReset().mockResolvedValue({ choices: CHOICES, plan: null, sign_in: null });
    plans.testPlan.mockReset().mockResolvedValue({ ok: true, message: "Claude answered." });
    plans.signOutOfPlan.mockReset().mockResolvedValue({ revoked: true });
    plans.getPlanModels.mockReset().mockResolvedValue([]);
  });

  it("offers the four choices with none chosen, and tests none, while no AI is connected", async () => {
    renderSection({ "curator.provider": "none" });
    await act(async () => {});

    expect(aiCard().getByText("Not connected")).toBeInTheDocument();
    const radios = picker().getAllByRole("radio");
    expect(radios).toHaveLength(4);
    for (const [index, name] of NAMES.entries()) {
      expect(radios[index]).toHaveAccessibleName(name);
      expect(radios[index]).not.toBeChecked();
    }
    for (const name of ["Change", "Test", "Remove", "Cancel"]) {
      expect(aiCard().queryByRole("button", { name })).not.toBeInTheDocument();
    }
    expect(screen.queryByText(/This replaces/)).not.toBeInTheDocument();
    expect(testConnection).not.toHaveBeenCalledWith("llm");
  });

  it.each([
    ["API key", "From Claude, OpenAI or Gemini. Billed by use.", () => keyBox()],
    [
      "OpenRouter",
      "One sign-in for Claude, GPT, Gemini and Grok models. Billed by use.",
      () => aiCard().getByRole("button", { name: "Continue with OpenRouter" }),
    ],
    [
      "AI plan",
      "Use your ChatGPT, Claude or GitHub Copilot plan. It makes one list at a time and counts towards your plan’s limits.",
      () => aiCard().getByRole("group", { name: "Which plan do you have?" }),
    ],
    ["Your own server", "For a model you run yourself, such as Ollama or LM Studio.", () => aiCard().getByLabelText("Server URL")],
  ])("shows %s's line and its own way to connect", async (name, line, asks) => {
    renderSection({ "curator.provider": "none" });
    await act(async () => {});

    expect(aiCard().getByText(line)).toBeInTheDocument();
    await choose(name);

    await waitFor(() => expect(asks()).toBeInTheDocument());
  });

  it("drops a half-typed key when the provider or the choice changes", async () => {
    renderSection({ "curator.provider": "none" });
    await choose("API key");
    await userEvent.type(keyBox(), "sk-half");

    await provider("OpenAI");
    expect(keyBox("OpenAI")).toHaveValue("");
    await userEvent.type(keyBox("OpenAI"), "sk-other");
    await choose("Your own server");
    expect(aiCard().getByLabelText("API key (optional)")).toHaveValue("");
    await choose("API key");
    expect(keyBox()).toHaveValue("");
  });

  it("keeps the AI in use, and saves nothing, when a new key doesn't answer", async () => {
    renderSection(openAi);
    await aiCard().findByText("OpenAI, connected");
    await change();
    await provider("Claude");
    testConnection.mockResolvedValueOnce({ ok: false, message: "Claude refused the key." });

    await userEvent.click(keyBox());
    await userEvent.paste("sk-bad");

    expect(await aiCard().findByText("Claude refused the key.")).toBeInTheDocument();
    expect(testConnection).toHaveBeenLastCalledWith("llm", expect.objectContaining({ "curator.api_key": "sk-bad" }));
    expect(aiCard().getByText("Still using OpenAI.")).toBeInTheDocument();
    expect(keyBox()).toHaveValue("sk-bad");
    expect(putSettings).not.toHaveBeenCalled();

    await userEvent.click(aiCard().getByRole("button", { name: "Save anyway" }));

    await waitFor(() =>
      expect(putSettings).toHaveBeenCalledWith({
        "curator.provider": "anthropic",
        "curator.api_key": "sk-bad",
        "curator.model": "claude-haiku-4-5",
        "curator.agent_model": "",
      }),
    );
  });

  it("doesn't test a key again straight after testing and saving it, and moves focus to the card", async () => {
    const { refresh } = renderSection({ "curator.provider": "none" });
    await choose("API key");
    testConnection.mockClear();

    await userEvent.click(keyBox());
    await userEvent.paste("sk-good");
    await waitFor(() => expect(putSettings).toHaveBeenCalled());
    await act(async () => {});
    refresh({ "curator.provider": "anthropic", "curator.api_key": "•••••" });

    expect(await aiCard().findByText("Claude, connected")).toBeInTheDocument();
    expect(testConnection.mock.calls.filter(([service]) => service === "llm")).toHaveLength(1);
    expect(aiCard().getByRole("heading", { name: "AI" })).toHaveFocus();
  });

  it("says that a key from another provider replaces the one in use", async () => {
    renderSection(openAi);
    await change();
    expect(aiCard().queryByText(/This replaces/)).not.toBeInTheDocument();

    await provider("Claude");

    expect(aiCard().getByText("This replaces OpenAI.")).toBeInTheDocument();
  });

  it("closes once a new key is saved, though the owner typed while it was being saved", async () => {
    let finishSaving = () => {};
    putSettings.mockImplementationOnce(() => new Promise((done) => (finishSaving = () => done({}))));
    renderSection(openAi);
    await change();
    await userEvent.click(keyBox("OpenAI"));
    await userEvent.paste("sk-new");
    await waitFor(() => expect(putSettings).toHaveBeenCalled());

    await userEvent.type(keyBox("OpenAI"), "x");
    await act(async () => finishSaving());

    await waitFor(() =>
      expect(aiCard().queryByRole("group", { name: "Which AI to connect" })).not.toBeInTheDocument(),
    );
    expect(aiCard().getByText("OpenAI, connected")).toBeInTheDocument();
  });

  it("returns focus to Change after Cancel", async () => {
    renderSection(openAi);
    await change();

    await userEvent.click(aiCard().getByRole("button", { name: "Cancel" }));

    expect(aiCard().queryByRole("group", { name: "Which AI to connect" })).not.toBeInTheDocument();
    expect(aiCard().getByRole("button", { name: "Change" })).toHaveFocus();
  });

  it("says a plan's sign-in ended, and offers to sign in again", async () => {
    plans.getPlans.mockResolvedValue({ ...signedIn(true), plan: { ...signedIn(true).plan, connected: false } });
    renderSection({ "curator.provider": "plan" });

    expect(await aiCard().findByRole("alert")).toHaveTextContent("Claude signed you out, so AI features have stopped.");
    expect(aiCard().getByText("Claude plan, signed out")).toBeInTheDocument();
    await userEvent.click(aiCard().getByRole("button", { name: "Sign in again" }));

    expect(picker().getByRole("radio", { name: "AI plan" })).toBeChecked();
    expect(aiCard().getByRole("button", { name: "Continue with Claude" })).toBeInTheDocument();
  });

  it("counts a plan in use as connected, and runs its test only when asked", async () => {
    plans.getPlans.mockResolvedValue(signedIn(true));
    renderSection({ "curator.provider": "plan" });

    expect(await aiCard().findByText("Claude plan, connected")).toBeInTheDocument();
    expect(await aiCard().findByRole("combobox", { name: "Model" })).toBeInTheDocument();
    expect(aiCard().getByText("sarah@example.com")).toBeInTheDocument();
    expect(aiCard().getAllByRole("button", { name: "Test" })).toHaveLength(1);
    expect(plans.testPlan).not.toHaveBeenCalled();

    await userEvent.click(aiCard().getByRole("button", { name: "Test" }));

    expect(await aiCard().findByText("Claude answered.")).toBeInTheDocument();
    expect(testConnection).not.toHaveBeenCalledWith("llm");
  });

  it("forgets a plan's test result once its model changes", async () => {
    plans.getPlans.mockResolvedValue(signedIn(true));
    plans.getPlanModels.mockResolvedValue([{ id: "opus", name: "Opus" }]);
    plans.savePlan.mockResolvedValue({ ...signedIn(true), plan: { ...signedIn(true).plan, model: "opus" } });
    renderSection({ "curator.provider": "plan" });
    await userEvent.click(await aiCard().findByRole("button", { name: "Test" }));
    await aiCard().findByText("Claude answered.");

    await aiCard().findByRole("option", { name: "Opus" });
    await userEvent.selectOptions(aiCard().getByRole("combobox", { name: "Model" }), "opus");

    await waitFor(() => expect(aiCard().queryByText("Claude answered.")).not.toBeInTheDocument());
    expect(plans.testPlan).toHaveBeenCalledOnce();
  });

  it("forgets a plan's test result once it is signed in to again", async () => {
    plans.getPlans.mockResolvedValue(signedIn(true));
    plans.testPlan.mockResolvedValue({ ok: false, message: "Claude didn’t accept the sign-in." });
    const { client } = renderSection({ "curator.provider": "plan" });
    await userEvent.click(await aiCard().findByRole("button", { name: "Test" }));
    await aiCard().findByText("Claude didn’t accept the sign-in.");

    plans.getPlans.mockResolvedValue({ ...signedIn(true), sign_in: signIn("checking") });
    await act(() => client.refetchQueries({ queryKey: queryKeys.plans }));
    await waitFor(() => expect(picker().getByRole("radio", { name: "AI plan" })).toBeChecked());
    plans.getPlans.mockResolvedValue({ ...signedIn(true), sign_in: signIn("done") });
    await act(() => client.refetchQueries({ queryKey: queryKeys.plans }));

    await waitFor(() => expect(aiCard().queryByText("Claude didn’t accept the sign-in.")).not.toBeInTheDocument());
    expect(aiCard().getByText("Claude plan, connected")).toBeInTheDocument();
  });

  it("keeps a test result through Change and Cancel, though the server still says a sign-in finished", async () => {
    plans.getPlans.mockResolvedValue({ ...signedIn(true), sign_in: signIn("done") });
    plans.testPlan.mockResolvedValue({ ok: false, message: "Claude didn’t respond." });
    renderSection({ "curator.provider": "plan" });
    await userEvent.click(await aiCard().findByRole("button", { name: "Test" }));
    await aiCard().findByText("Claude didn’t respond.");

    await change();
    await act(async () => {});
    await userEvent.click(aiCard().getByRole("button", { name: "Cancel" }));

    expect(aiCard().getByText("Claude plan, connection failed")).toBeInTheDocument();
    expect(aiCard().getByText("Claude didn’t respond.")).toBeInTheDocument();
  });

  it("asks before removing a plan in use, then signs out of it", async () => {
    plans.getPlans.mockResolvedValue(signedIn(true));
    renderSection({ "curator.provider": "plan" });
    await aiCard().findByText("Claude plan, connected");

    await userEvent.click(aiCard().getByRole("button", { name: "Remove" }));
    expect(aiCard().getByText("Remove? AI features will stop.")).toBeInTheDocument();
    expect(plans.signOutOfPlan).not.toHaveBeenCalled();
    await userEvent.click(aiCard().getByRole("button", { name: "Remove" }));

    await waitFor(() => expect(plans.signOutOfPlan).toHaveBeenCalledOnce());
    expect(resetSettings).not.toHaveBeenCalled();
  });

  it("says that another choice replaces the plan in use", async () => {
    plans.getPlans.mockResolvedValue(signedIn(true));
    renderSection({ "curator.provider": "plan" });
    await aiCard().findByText("Claude plan, connected");
    await change();

    for (const name of ["OpenRouter", "API key", "Your own server"]) {
      await choose(name);
      expect(aiCard().getByText("This replaces Claude plan.")).toBeInTheDocument();
    }
  });

  it("offers a signed-in plan that isn't in use, naming what it would replace", async () => {
    plans.getPlans.mockResolvedValue(signedIn(false));
    renderSection(openAi);
    await change();
    await choose("AI plan");

    expect(await aiCard().findByText("You’re signed in to Claude.")).toBeInTheDocument();
    expect(aiCard().getByText("This replaces OpenAI.")).toBeInTheDocument();
    expect(aiCard().getByRole("button", { name: "Use this plan" })).toBeInTheDocument();
    expect(aiCard().getByRole("button", { name: "Sign out" })).toBeInTheDocument();
  });

  describe("one AI connection at a time", () => {
    const openRouter = {
      "curator.provider": "openai_compatible",
      "curator.openai_base_url": "https://openrouter.ai/api/v1",
      "curator.api_key": "•••••",
      "curator.model": "~openai/gpt-luna-latest",
    };

    beforeEach(() => getCuratorModels.mockClear());

    it("shows OpenRouter in use with its models", async () => {
      renderSection(openRouter);

      expect(await aiCard().findByText("OpenRouter, connected")).toBeInTheDocument();
      for (const name of ["Change", "Test", "Remove"]) {
        expect(aiCard().getByRole("button", { name })).toBeInTheDocument();
      }
      expect(aiCard().getByLabelText("Model (blank = a sensible default)")).toBeInTheDocument();
      expect(aiCard().getByLabelText("Model for AI rows")).toBeInTheDocument();
      expect(screen.queryByText(/This replaces/)).not.toBeInTheDocument();
    });

    it.each(["API key", "AI plan", "Your own server"])(
      "says beside %s that it replaces OpenRouter",
      async (name) => {
        renderSection(openRouter);
        await change();
        await choose(name);
        if (name === "AI plan") await userEvent.click(await aiCard().findByRole("button", { name: "Claude" }));

        expect(aiCard().getByText("This replaces OpenRouter.")).toBeInTheDocument();
      },
    );

    it("signs in to OpenRouter again from Change, then tests the new key", async () => {
      renderSection(openRouter);
      await change();
      await userEvent.click(aiCard().getByRole("button", { name: "Sign in again" }));
      await userEvent.click(await aiCard().findByLabelText("Paste the code OpenRouter shows you"));
      testConnection.mockClear();
      await userEvent.paste("new-code");

      await waitFor(() => expect(finishOpenRouter).toHaveBeenCalledWith("new-code"));
      // Signing in tests the key, so it isn't tested again.
      expect(testConnection).not.toHaveBeenCalledWith("llm");
      expect(aiCard().queryByRole("group", { name: "Which AI to connect" })).not.toBeInTheDocument();
    });

    it("removes everything the connection saved", async () => {
      renderSection(openRouter);
      await userEvent.click(aiCard().getByRole("button", { name: "Remove" }));
      await userEvent.click(aiCard().getByRole("button", { name: "Remove" }));

      await waitFor(() =>
        expect(resetSettings).toHaveBeenCalledWith([
          "curator.provider",
          "curator.model",
          "curator.agent_model",
          "curator.api_key",
          "curator.openai_base_url",
        ]),
      );
    });

    it("never gives a newly added server the saved key, to list models or on Save", async () => {
      renderSection(openRouter);
      await change();
      await choose("Your own server");
      expect(aiCard().getByText("This replaces OpenRouter.")).toBeInTheDocument();
      expect(aiCard().getByLabelText("API key (optional)")).toHaveValue("");
      expect(aiCard().queryByText(/server address changed/)).not.toBeInTheDocument();

      // Fake from here, so the wait before the models are listed can be skipped over.
      getCuratorModels.mockClear();
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
      await user.clear(aiCard().getByLabelText("Server URL"));
      await user.type(aiCard().getByLabelText("Server URL"), "http://box:11434");
      await act(() => vi.advanceTimersByTimeAsync(700));
      // The server would fill in the saved key, so no list is asked for until there is a new one.
      expect(getCuratorModels).not.toHaveBeenCalled();
      await user.click(aiCard().getByRole("button", { name: "Save & test" }));

      await waitFor(() => expect(putSettings).toHaveBeenCalledWith({
        "curator.provider": "openai_compatible",
        "curator.openai_base_url": "http://box:11434",
        "curator.api_key": "",
        "curator.model": "",
        "curator.agent_model": "",
      }));
    });

    it("needs a key before another provider can take over", async () => {
      renderSection(openRouter);
      await change();
      await choose("API key");
      await provider("OpenAI");
      expect(aiCard().getByRole("button", { name: "Save & test" })).toBeDisabled();

      await userEvent.type(keyBox("OpenAI"), "sk-new");
      await saveAndTest();

      await waitFor(() =>
        expect(putSettings).toHaveBeenCalledWith({
          "curator.provider": "openai",
          "curator.api_key": "sk-new",
          "curator.model": "gpt-6-luna",
          "curator.agent_model": "",
        }),
      );
    });

    it("signs in to OpenRouter from Settings, saying what it replaces first", async () => {
      renderSection({ "curator.provider": "anthropic", "curator.api_key": "•••••" });
      await change();
      await choose("OpenRouter");
      expect(aiCard().getByText("This replaces Claude.")).toBeInTheDocument();

      await userEvent.click(aiCard().getByRole("button", { name: "Continue with OpenRouter" }));
      await userEvent.click(await aiCard().findByLabelText("Paste the code OpenRouter shows you"));
      await userEvent.paste("the-code");

      await waitFor(() => expect(finishOpenRouter).toHaveBeenCalledWith("the-code"));
    });
  });

  describe("the Webhook card", () => {
    const saved = {
      "notify.webhook.url": "•••••",
      "notify.webhook.auth_header_name": "Authorization",
      "notify.webhook.auth_header_value": "•••••",
    };

    it("never sends a message just because Settings was opened", async () => {
      // Every other card tests itself on load. This one's test POSTS A MESSAGE into the owner's channel.
      renderSection({ ...saved, "notify.webhook.enabled": true });
      const card = screen.getByTestId("connection-notify");
      await act(async () => {});
      expect(testConnection).not.toHaveBeenCalledWith("notify");
      await userEvent.click(within(card).getByRole("button", { name: /Send a test/i }));
      await waitFor(() => expect(testConnection).toHaveBeenCalledWith("notify"));
    });

    it("cannot send a test while alerts are off, and says why", async () => {
      renderSection(saved);
      const card = within(screen.getByTestId("connection-notify"));
      await act(async () => {});

      expect(card.getByRole("button", { name: /Send a test/i })).toBeDisabled();
      expect(card.getByLabelText("Turn on alerts first")).toBeInTheDocument();
    });

    it("edits the address and the auth header in one form", async () => {
      renderSection({});
      const card = screen.getByTestId("connection-notify");
      await userEvent.click(within(card).getByRole("button", { name: /Set up/i }));
      await userEvent.type(within(card).getByLabelText(/^Address/i), "https://hooks.example/x");
      await userEvent.clear(within(card).getByLabelText(/Header name/i));
      await userEvent.type(within(card).getByLabelText(/Header name/i), "X-Api-Key");
      await userEvent.type(within(card).getByLabelText(/Header value/i), "k3y");
      await userEvent.click(within(card).getByRole("button", { name: /^Save$/i }));
      await waitFor(() =>
        expect(putSettings).toHaveBeenCalledWith({
          "notify.webhook.url": "https://hooks.example/x",
          "notify.webhook.auth_header_name": "X-Api-Key",
          "notify.webhook.auth_header_value": "k3y",
        }),
      );
    });

    it("explains how to stop sending the header", async () => {
      renderSection(saved);
      const card = screen.getByTestId("connection-notify");
      await userEvent.click(within(card).getByRole("button", { name: /^Edit$/i }));
      expect(within(card).getByText(/Clear the name to stop sending a header/i)).toBeInTheDocument();
    });

    describe("the line saying what the webhook sends", () => {
      const address = { "notify.webhook.url": "•••••" };
      const card = () => within(screen.getByTestId("connection-notify"));

      it("says nothing is sent yet while the switch is off, with no link to the section it is in", () => {
        renderSection({ ...address, "notify.webhook.enabled": false });
        expect(card().getByText("Not sending yet. Turn on Send alerts.")).toBeInTheDocument();
        expect(card().queryByRole("link", { name: /Notifications/i })).toBeNull();
      });

      it("counts what it sends once it is on", () => {
        renderSection({
          ...address,
          "notify.webhook.enabled": true,
          "notify.webhook.events": ["run.failed", "privacy.exposure"],
        });
        expect(card().getByText("Sends 2 kinds of alert, chosen below.")).toBeInTheDocument();
      });

      it("says when it is on with nothing ticked", () => {
        renderSection({ ...address, "notify.webhook.enabled": true, "notify.webhook.events": [] });
        expect(card().getByText("On, but nothing is ticked. Choose what to send below.")).toBeInTheDocument();
      });

      it("appears as soon as an address is saved, not before", () => {
        const { refresh } = renderSection({});
        expect(card().queryByText(/Not sending yet/)).toBeNull();
        refresh({ ...address });
        expect(card().getByText(/Not sending yet/)).toBeInTheDocument();
      });
    });

    it("removes the address and the header together", async () => {
      renderSection(saved);
      const card = screen.getByTestId("connection-notify");
      await userEvent.click(within(card).getByRole("button", { name: /Remove Webhook connection/i }));
      await userEvent.click(within(card).getByRole("button", { name: /^Remove$/i }));
      // Reset, not blanked: a blank header name would replace the default "Authorization".
      await waitFor(() =>
        expect(resetSettings).toHaveBeenCalledWith([
          "notify.webhook.url",
          "notify.webhook.auth_header_name",
          "notify.webhook.auth_header_value",
        ]),
      );
      expect(putSettings).not.toHaveBeenCalled();
    });
  });

  describe("the one Web search card", () => {
    it("is a single card, not one per backend", () => {
      // Exa and SearXNG are two ways to do ONE thing, so they are one connection with a choice
      // inside it — the same shape as the AI provider card, not a card each.
      renderSection({});
      expect(screen.getByTestId("connection-web")).toBeInTheDocument();
      expect(screen.getByText("AI web search")).toBeInTheDocument();
    });

    it("shows only the chosen backend's fields", async () => {
      renderSection({ "llm_web.search_provider": "searxng" });
      const card = screen.getByTestId("connection-web");
      await userEvent.click(
        within(card).getByRole("button", { name: /edit|set up/i }),
      );

      expect(
        within(card).getByLabelText(/SearXNG address/i),
      ).toBeInTheDocument();
      expect(
        within(card).queryByLabelText(/Exa API key/i),
      ).not.toBeInTheDocument();
    });

    it("swaps the fields when the backend is switched", async () => {
      renderSection({ "llm_web.search_provider": "exa" });
      const card = screen.getByTestId("connection-web");
      await userEvent.click(
        within(card).getByRole("button", { name: /edit|set up/i }),
      );
      expect(within(card).getByLabelText(/Exa API key/i)).toBeInTheDocument();
      expect(within(card).queryByLabelText(/SearXNG address/i)).not.toBeInTheDocument();

      await userEvent.click(
        within(card).getByRole("button", { name: /SearXNG/i }),
      );
      expect(
        within(card).getByLabelText(/SearXNG address/i),
      ).toBeInTheDocument();
      expect(
        within(card).queryByLabelText(/Exa API key/i),
      ).not.toBeInTheDocument();
    });

    it("offers an optional Keenable key and none of the other backends' fields", async () => {
      renderSection({ "llm_web.search_provider": "keenable" });
      const card = screen.getByTestId("connection-web");
      await userEvent.click(
        within(card).getByRole("button", { name: /edit|set up/i }),
      );
      expect(
        within(card).getByLabelText(/Keenable API key \(optional/i),
      ).toBeInTheDocument();
      expect(within(card).queryByLabelText(/Exa API key/i)).not.toBeInTheDocument();
      expect(within(card).queryByLabelText(/SearXNG address/i)).not.toBeInTheDocument();
    });

    it("tests Keenable with no key saved, because choosing it is the whole setup", async () => {
      renderSection({
        "llm_web.search_provider": "keenable",
        "curator.provider": "anthropic",
      });
      await waitFor(() =>
        expect(testConnection.mock.calls.map((c) => c[0])).toContain("keenable"),
      );
    });

    it("says in the hint that Keenable logs queries with or without a key", async () => {
      const card = await openWebSearchCard({
        "llm_web.search_provider": "keenable",
      });
      expect(
        within(card).getByText(/logs queries and IP addresses, with or without a key/i),
      ).toBeInTheDocument();
    });

    it("tests the backend you switched TO, not the one you left", async () => {
      // `service` is derived from SAVED settings, so a Test fired straight after Save probes the
      // PREVIOUS backend — and reports a green "Connection OK" for an instance never contacted.
      const { refresh } = renderSection({
        "llm_web.search_provider": "exa",
        "exa.apikey": "•••••",
      });
      const card = screen.getByTestId("connection-web");
      await userEvent.click(
        within(card).getByRole("button", { name: /edit|set up/i }),
      );
      await userEvent.click(
        within(card).getByRole("button", { name: "SearXNG" }),
      );
      await userEvent.type(
        within(card).getByLabelText(/SearXNG address/i),
        "http://searx.local:8080",
      );
      await userEvent.click(
        within(card).getByRole("button", { name: /^save$/i }),
      );

      // What the real page does once the save invalidates the settings query.
      refresh({
        "llm_web.search_provider": "searxng",
        "exa.apikey": "•••••",
        "searxng.url": "http://searx.local:8080",
      } as unknown as Settings);

      await waitFor(() =>
        expect(testConnection.mock.calls.at(-1)?.[0]).toBe("searxng"),
      );
    });

    it("never auto-probes the provider's own search — that probe costs a real search", async () => {
      // The card auto-tests on load to colour its dot, and the `native_search` probe performs a
      // REAL billable web search — so it must never be what gets fired. Asserting the POSITIVE
      // (that it probed "llm" instead) keeps this honest: the old form only checked that
      // "native_search" was absent, which went green whatever the component did once that string
      // became unreachable.
      renderSection({
        "curator.provider": "anthropic",
        "llm_web.search_provider": "native",
      });
      await waitFor(() => expect(getRuns).toHaveBeenCalled());
      const probed = testConnection.mock.calls.map((c) => c[0]);
      expect(probed).not.toContain("native_search");
      expect(probed).toContain("llm");
    });

    it("runs the provider's own search when its button is pressed, and shows what came back", async () => {
      testConnection.mockImplementation((service: string) =>
        Promise.resolve(
          service === "native_search"
            ? { ok: false, message: "The provider answered, but its web search returned no titles." }
            : { ok: true, message: "ok" },
        ),
      );
      renderSection({ "curator.provider": "anthropic", "llm_web.search_provider": "native" });

      await userEvent.click(await screen.findByRole("button", { name: "Test web search" }));

      expect(testConnection).toHaveBeenCalledWith("native_search");
      expect(await screen.findByText(/web search returned no titles/)).toBeInTheDocument();
      testConnection.mockImplementation(() => Promise.resolve({ ok: true, message: "ok" }));
    });

    it("offers no web search test when an external backend does the searching", async () => {
      renderSection({ "curator.provider": "anthropic", "llm_web.search_provider": "searxng" });
      await waitFor(() => expect(getRuns).toHaveBeenCalled());

      expect(screen.queryByRole("button", { name: "Test web search" })).not.toBeInTheDocument();
    });

    it("does auto-probe an external backend, which is cheap", async () => {
      renderSection({
        "llm_web.search_provider": "searxng",
        "searxng.url": "http://searx.local:8080",
      });
      await waitFor(() =>
        expect(testConnection.mock.calls.map((c) => c[0])).toContain("searxng"),
      );
    });

    it("summarises which backend is in play", () => {
      renderSection({
        "llm_web.search_provider": "searxng",
        "searxng.url": "http://searx.local:8080",
      });
      expect(
        screen.getByText(/SearXNG at http:\/\/searx.local:8080/),
      ).toBeInTheDocument();
    });

    async function openWebSearchCard(settings: Settings) {
      renderSection(settings);
      const card = screen.getByTestId("connection-web");
      await userEvent.click(
        within(card).getByRole("button", { name: /edit|set up/i }),
      );
      return card;
    }

    it("keeps the depth buttons to a name, with no price crammed in", async () => {
      // Buttons reading "Thorough — $0.012, recommended" made the row unreadable, so the trade-off
      // moved to one line under the row. The names are Exa's own, so the setting can be checked
      // against their dashboard — and only the three modes that actually return titles are offered.
      const card = await openWebSearchCard({
        "llm_web.search_provider": "exa",
        "exa.search_type": "deep-lite",
      });
      const depth = within(card).getByRole("group", { name: /search depth/i });
      const names = within(depth)
        .getAllByRole("button")
        .map((b) => b.textContent?.trim());
      expect(names).toEqual(["Instant", "Auto", "Deep lite", "Deep"]);
    });

    it("explains the depth you have selected, and only that one", async () => {
      const card = await openWebSearchCard({
        "llm_web.search_provider": "exa",
        "exa.search_type": "deep-lite",
      });
      expect(within(card).getByText("Recommended.")).toBeInTheDocument();
      expect(within(card).queryByText(/vary run to run/i)).not.toBeInTheDocument();

      await userEvent.click(
        within(card).getByRole("button", { name: "Instant" }),
      );
      expect(within(card).getByText(/vary run to run/i)).toBeInTheDocument();
      expect(
        within(card).queryByText("Recommended."),
      ).not.toBeInTheDocument();
    });

    it("falls back to the default depth's explanation when none is saved", async () => {
      // A server upgraded from before this setting existed has no stored value, and the backend
      // defaults it to deep-lite — so the blank must read as Deep lite, not as no explanation.
      const card = await openWebSearchCard({
        "llm_web.search_provider": "exa",
      });
      expect(within(card).getByText("Recommended.")).toBeInTheDocument();
    });

    it("says Gemini doesn't search, without blocking the choice", async () => {
      renderSection({ "curator.provider": "google", "llm_web.search_provider": "native" });
      expect(screen.getByText(/doesn’t search the web/)).toBeInTheDocument();
      expect(screen.getByText("Gemini, without a web search")).toBeInTheDocument();
      expect(screen.getByText("A test asks Gemini for a few titles, which Google bills.")).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Test web search" })).not.toBeInTheDocument();
      expect(screen.queryByText(/own web search/)).not.toBeInTheDocument();
      await change();
      expect(aiCard().getByRole("button", { name: "Gemini" })).toBeEnabled();
    });

    it.each(["native", "exa", "searxng", "keenable"])(
      "offers every provider whatever the search backend is (%s)",
      async (backend) => {
        renderSection({ "llm_web.search_provider": backend });
        await choose("API key");
        for (const name of ["Claude", "OpenAI", "Gemini"]) {
          expect(aiCard().getByRole("button", { name })).not.toHaveAttribute("aria-disabled", "true");
        }
      },
    );

    it("keeps the provider out of the web search card, and the search backend out of the provider's", async () => {
      renderSection({});
      await choose("API key");
      expect(aiCard().getByRole("group", { name: "AI provider" })).toBeInTheDocument();
      expect(aiCard().queryByRole("group", { name: "Where to search" })).not.toBeInTheDocument();
      const web = screen.getByTestId("connection-web");
      await userEvent.click(within(web).getByRole("button", { name: /set up/i }));
      expect(within(web).queryByRole("group", { name: "Which AI to connect" })).not.toBeInTheDocument();
    });

    it.each(["none", "openai_compatible"])(
      "says what is missing when the provider (%s) can't search by itself",
      async (provider) => {
        const web = await openWebSearchCard({ "curator.provider": provider });
        expect(
          within(web).getByText(
            "Claude and GPT search by themselves, and Gemini answers from what it knows. For another provider, pick Exa, SearXNG or Keenable.",
          ),
        ).toBeInTheDocument();
      },
    );

    it("tests the provider alone from its own card", async () => {
      renderSection({ "curator.provider": "anthropic", "llm_web.search_provider": "searxng" });
      const ai = screen.getByTestId("connection-llm");
      await waitFor(() => expect(testConnection).toHaveBeenCalledWith("llm"));
      testConnection.mockClear();
      await userEvent.click(within(ai).getByRole("button", { name: /^Test$/ }));
      expect(testConnection.mock.calls.map((c) => c[0])).toEqual(["llm"]);
    });

    it("tells you Exa reads its own results, so no AI is needed", async () => {
      // The setting that used to fail silently and expensively: Exa with the provider set to None
      // paid for every search and threw the titles away. Exa extracts them itself, so this is the
      // one combination that works keyless — and nothing said so.
      const card = await openWebSearchCard({
        "llm_web.search_provider": "exa",
        "curator.provider": "none",
      });
      expect(
        within(card).getByText(/reads its own results/i),
      ).toBeInTheDocument();
    });

    it("tells you SearXNG DOES need one, because it extracts nothing", async () => {
      // The asymmetry that makes this per-backend rather than one sentence: SearXNG returns raw
      // snippets, so something has to read them.
      const card = await openWebSearchCard({
        "llm_web.search_provider": "searxng",
        "curator.provider": "none",
      });
      expect(
        within(card).getByText(/It needs an AI provider to read its web snippets/),
      ).toBeInTheDocument();
    });

    it("probes the AI provider when the chosen backend has no key yet", async () => {
      // There is no search to probe, and a probe of one would say "Connection failed" beside a
      // working AI key.
      renderSection({
        "llm_web.search_provider": "exa",
        "curator.provider": "anthropic",
        "curator.api_key": "•••••",
      });
      await waitFor(() => expect(testConnection).toHaveBeenCalledWith("llm"));
      expect(testConnection).not.toHaveBeenCalledWith("exa");
    });

    it("probes the external backend once its key is saved", async () => {
      renderSection({
        "llm_web.search_provider": "exa",
        "exa.apikey": "•••••",
      });
      await waitFor(() =>
        expect(testConnection.mock.calls.map((c) => c[0])).toContain("exa"),
      );
    });

    it("says on the closed card that SearXNG needs a provider when none is set", () => {
      renderSection({ "llm_web.search_provider": "searxng", "curator.provider": "none" });
      expect(screen.getByText(/Needs an AI provider to read its results/)).toBeInTheDocument();
    });
  });

  it("links the key page of the provider in use", async () => {
    // Covers the real wiring, the `curator.provider` settings key and findProvider().keyUrl.
    renderSection({ "curator.provider": "google" });
    await change();

    expect(aiCard().getByRole("link", { name: "Open Gemini’s key page" })).toHaveAttribute("href", findProvider("google")!.keyUrl!);
  });

  it("points the TMDB card's 'Get a key' at the TMDB API settings page", async () => {
    renderSection({});
    const card = screen.getByTestId("connection-tmdb");
    await userEvent.click(
      within(card).getByRole("button", { name: /set up/i }),
    );

    expect(
      within(card).getByRole("link", { name: /get a key/i }),
    ).toHaveAttribute("href", "https://www.themoviedb.org/settings/api");
  });

  it("points the Plex token field at Plex's token article", async () => {
    renderSection({});
    const card = screen.getByTestId("connection-plex");
    await userEvent.click(
      within(card).getByRole("button", { name: /set up/i }),
    );

    expect(
      within(card).getByRole("link", { name: /find your token/i }),
    ).toHaveAttribute(
      "href",
      "https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/",
    );
  });

  it("adds up the searches of a night's chained runs, not just the last run's", async () => {
    const night = (id: number, started: string, finished: string, searches: number) => ({
      id,
      status: "ok",
      trigger: "schedule",
      dry_run: false,
      started_at: started,
      finished_at: finished,
      stats: { exa_searches: searches },
    });
    getRuns.mockResolvedValue([
      night(13, "2026-07-20T04:30:00Z", "2026-07-20T04:32:00Z", 0),
      night(12, "2026-07-20T03:30:00Z", "2026-07-20T04:31:00Z", 102),
    ]);
    renderSection({ "exa.apikey": "•••••" });
    const card = screen.getByTestId("connection-web");
    expect(await within(card).findByText(/Last run: 102 web searches/)).toBeInTheDocument();
  });

  it("shows the last run's web-search count, without claiming it was billed", async () => {
    // Exa has no live-quota endpoint, so the most recent finished run's search count stands in for
    // "usage" — and it's a count of searches, never tokens.
    getRuns.mockResolvedValue([
      {
        id: 2,
        finished_at: "2026-07-20T03:31:00Z",
        stats: { exa_searches: 46 },
      },
      {
        id: 1,
        finished_at: "2026-07-19T03:31:00Z",
        stats: { exa_searches: 12 },
      },
    ]);
    renderSection({ "exa.apikey": "•••••" });
    const card = screen.getByTestId("connection-web");
    expect(
      await within(card).findByText(/Last run: 46 web searches/),
    ).toBeInTheDocument();
    // The count alone reads as broken — it is far below "people x titles" and swings run to run.
    // The cache is the reason, and this line is the only place the owner is told their picks can
    // trail a new release. Asserted separately because the count regex above is unanchored and
    // matched happily when this sentence did not exist at all.
    expect(
      await within(card).findByText(
        /Results are reused for 7 days/,
      ),
    ).toBeInTheDocument();
  });

  it("omits the Exa usage note when no key is saved", async () => {
    getRuns.mockResolvedValue([
      {
        id: 1,
        finished_at: "2026-07-20T03:31:00Z",
        stats: { exa_searches: 46 },
      },
    ]);
    const { client } = renderSection({});
    const card = screen.getByTestId("connection-web");
    // Settle the runs query first. Asserting straight away passed whatever the component did,
    // because the note cannot be on screen before the data it renders has arrived.
    await waitFor(() => expect(client.getQueryState(queryKeys.runs)?.status).toBe("success"));
    expect(within(card).queryByText(/Last run:/)).not.toBeInTheDocument();
  });

  it("omits the Exa usage note when a key is saved but no run has finished yet", async () => {
    // Fresh install: key configured, but nothing has run — no count to show, so no note.
    getRuns.mockResolvedValue([]);
    const { client } = renderSection({ "exa.apikey": "•••••" });
    const card = screen.getByTestId("connection-web");
    // Let the runs query settle so a late-arriving footnote would have rendered.
    await waitFor(() => expect(client.getQueryState(queryKeys.runs)?.status).toBe("success"));
    expect(within(card).queryByText(/Last run:/)).not.toBeInTheDocument();
  });
});
