import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ConnectionsSection } from "@/components/settings/connections-section";
import type * as ApiModule from "@/lib/api";
import { findProvider } from "@/lib/providers";
import { queryKeys } from "@/lib/queries";
import type { Settings } from "@/lib/types";

const { putSettings, resetSettings, testConnection, getRuns, getCuratorModels, finishOpenRouter } = vi.hoisted(() => ({
  getCuratorModels: vi.fn((_body: unknown) => Promise.resolve({ provider: "openai_compatible", models: [] as string[] })),
  finishOpenRouter: vi.fn((_code: string) => Promise.resolve({ ok: true, message: "ok" })),
  resetSettings: vi.fn((_keys: string[]) => Promise.resolve({} as Settings)),
  putSettings: vi.fn((v: Settings) => Promise.resolve(v)),
  testConnection: vi.fn((_service: string) =>
    Promise.resolve({ ok: true, message: "ok" }),
  ),
  getRuns: vi.fn(() => Promise.resolve([] as unknown[])),
}));

vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof ApiModule>()),
  api: {
    putSettings: (v: Settings) => putSettings(v),
    resetSettings: (keys: string[]) => resetSettings(keys),
    testConnection: (service: string) => testConnection(service),
    getRuns: () => getRuns(),
    getCuratorModels: (body: unknown) => getCuratorModels(body),
    startOpenRouterSignIn: () => Promise.resolve({ url: "https://openrouter.ai/auth" }),
    finishOpenRouterSignIn: (code: string) => finishOpenRouter(code),
    getPlans: () => Promise.resolve({ choices: [], plan: null, sign_in: null }),
  },
}));

function renderSection(settings: Settings) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const ui = (s: Settings) => (
    <QueryClientProvider client={client}>
      <ConnectionsSection settings={s} />
    </QueryClientProvider>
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
  });

  it("says the AI choices are setup's, and that an AI plan goes alongside", async () => {
    renderSection({ "curator.provider": "none" });
    await act(async () => {});

    expect(
      screen.getByText("The same choices as setup. You can use an AI plan together with one of the others."),
    ).toBeInTheDocument();
  });

  it("offers each way of connecting and tests none while no AI is connected", async () => {
    renderSection({ "curator.provider": "none" });
    const card = within(screen.getByTestId("connection-llm"));
    await act(async () => {});

    expect(card.getByText("Not connected")).toBeInTheDocument();
    expect(card.getAllByText("Not added")).toHaveLength(2);
    for (const name of ["Continue with OpenRouter", "Add a key", "Add a server"]) {
      expect(card.getByRole("button", { name })).toBeInTheDocument();
    }
    expect(card.queryByRole("button", { name: /^Test$/ })).not.toBeInTheDocument();
    expect(card.queryByText(/This replaces/)).not.toBeInTheDocument();
    expect(testConnection).not.toHaveBeenCalledWith("llm");
  });

  describe("one AI connection at a time", () => {
    const openRouter = {
      "curator.provider": "openai_compatible",
      "curator.openai_base_url": "https://openrouter.ai/api/v1",
      "curator.api_key": "•••••",
      "curator.model": "~openai/gpt-luna-latest",
    };

    beforeEach(() => getCuratorModels.mockClear());

    it("shows OpenRouter in use, and says beside the others that they replace it", async () => {
      renderSection(openRouter);
      const inUse = within(screen.getByTestId("connection-openrouter"));

      expect(await inUse.findByText("Connected")).toBeInTheDocument();
      expect(inUse.getByRole("button", { name: "Edit" })).toBeInTheDocument();
      expect(inUse.getByRole("button", { name: "Remove OpenRouter connection" })).toBeInTheDocument();
      for (const id of ["connection-ai-key", "connection-ai-server"]) {
        expect(within(screen.getByTestId(id)).getByText("This replaces OpenRouter.")).toBeInTheDocument();
      }
    });

    it("signs in to OpenRouter again from Edit, then tests the new key", async () => {
      renderSection(openRouter);
      const card = within(screen.getByTestId("connection-openrouter"));
      await card.findByText("Connected");
      await userEvent.click(card.getByRole("button", { name: "Edit" }));
      await userEvent.click(card.getByRole("button", { name: "Sign in again" }));
      await userEvent.click(await card.findByLabelText("Paste the code OpenRouter shows you"));
      testConnection.mockClear();
      await userEvent.paste("new-code");

      await waitFor(() => expect(testConnection).toHaveBeenCalledWith("llm"));
      expect(finishOpenRouter).toHaveBeenCalledWith("new-code");
      expect(card.getByRole("button", { name: "Edit" })).toBeInTheDocument();
    });

    it("removes everything the connection saved", async () => {
      renderSection(openRouter);
      await userEvent.click(screen.getByRole("button", { name: "Remove OpenRouter connection" }));
      await userEvent.click(screen.getByRole("button", { name: /^Remove$/ }));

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
      const card = within(screen.getByTestId("connection-ai-server"));
      await userEvent.click(card.getByRole("button", { name: "Add a server" }));
      expect(card.getByText("This replaces OpenRouter.")).toBeInTheDocument();
      expect(card.getByRole("button", { name: "Save" })).toBeDisabled();
      expect(card.getByLabelText("API key (optional)")).toHaveValue("");
      expect(card.queryByText(/server address changed/)).not.toBeInTheDocument();

      // Fake from here, so the wait before the models are listed can be skipped over.
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
      await user.type(card.getByLabelText("Server URL"), "http://box:11434");
      await act(() => vi.advanceTimersByTimeAsync(700));
      expect(getCuratorModels).not.toHaveBeenCalled();
      await user.click(card.getByRole("button", { name: "Save" }));

      expect(putSettings).toHaveBeenCalledWith({
        "curator.provider": "openai_compatible",
        "curator.openai_base_url": "http://box:11434",
        "curator.api_key": "",
        "curator.model": "",
        "curator.agent_model": "",
      });
    });

    it("needs a key before an API key connection can take over", async () => {
      renderSection(openRouter);
      const card = within(screen.getByTestId("connection-ai-key"));
      await userEvent.click(card.getByRole("button", { name: "Add a key" }));
      await userEvent.click(card.getByRole("button", { name: "OpenAI" }));
      expect(card.getByRole("button", { name: "Save" })).toBeDisabled();

      await userEvent.type(card.getByLabelText("API key"), "sk-new");
      await userEvent.click(card.getByRole("button", { name: "Save" }));

      expect(putSettings).toHaveBeenCalledWith({
        "curator.provider": "openai",
        "curator.api_key": "sk-new",
        "curator.model": "",
        "curator.agent_model": "",
      });
    });

    it("signs in to OpenRouter from Settings, saying what it replaces first", async () => {
      renderSection({ "curator.provider": "anthropic", "curator.api_key": "•••••" });
      const card = within(screen.getByTestId("connection-openrouter"));
      expect(card.getByText("This replaces Claude.")).toBeInTheDocument();

      await userEvent.click(card.getByRole("button", { name: "Continue with OpenRouter" }));
      await userEvent.click(await card.findByLabelText("Paste the code OpenRouter shows you"));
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
      const ai = screen.getByTestId("connection-llm");
      await userEvent.click(within(ai).getByRole("button", { name: /edit/i }));
      expect(within(ai).getByRole("button", { name: "Gemini" })).toBeEnabled();
    });

    it.each(["native", "exa", "searxng", "keenable"])(
      "offers every provider whatever the search backend is (%s)",
      async (backend) => {
        renderSection({ "llm_web.search_provider": backend });
        const ai = screen.getByTestId("connection-llm");
        await userEvent.click(within(ai).getByRole("button", { name: "Add a key" }));
        for (const name of ["Claude", "OpenAI", "Gemini"]) {
          expect(within(ai).getByRole("button", { name })).not.toHaveAttribute("aria-disabled", "true");
        }
      },
    );

    it("keeps the provider out of the web search card, and the search backend out of the provider's", async () => {
      renderSection({});
      const ai = screen.getByTestId("connection-llm");
      await userEvent.click(within(ai).getByRole("button", { name: "Add a key" }));
      expect(within(ai).getByRole("group", { name: "AI provider" })).toBeInTheDocument();
      expect(within(ai).queryByRole("group", { name: "Where to search" })).not.toBeInTheDocument();
      const web = screen.getByTestId("connection-web");
      await userEvent.click(within(web).getByRole("button", { name: /set up/i }));
      expect(within(web).queryByRole("group", { name: "AI provider" })).not.toBeInTheDocument();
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

  it("links the AI curator's 'Get a key' to the SELECTED provider's real key page", async () => {
    // Covers the real wiring — the `curator.provider` settings key and findProvider().keyUrl — not
    // just the generic link mechanism. A typo in either would break this.
    renderSection({ "curator.provider": "google" });
    const card = screen.getByTestId("connection-llm");
    await userEvent.click(within(card).getByRole("button", { name: /edit/i }));

    const link = within(card).getByRole("link", { name: /get a key/i });
    expect(link).toHaveAttribute("href", findProvider("google")!.keyUrl!);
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
