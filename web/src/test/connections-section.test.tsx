import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ConnectionsSection } from "@/components/settings/connections-section";
import type * as ApiModule from "@/lib/api";
import { findProvider } from "@/lib/providers";
import { queryKeys } from "@/lib/queries";
import type { Settings } from "@/lib/types";

const { putSettings, resetSettings, testConnection, getRuns } = vi.hoisted(() => ({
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

/** An option with a reason stays focusable so the reason can be read, and picking it does nothing. */
async function expectGated(button: HTMLElement) {
  expect(button).toHaveAttribute("aria-disabled", "true");
  expect(button).toHaveAccessibleDescription();
  await userEvent.click(button);
  expect(button).toHaveAttribute("aria-pressed", "false");
}

describe("ConnectionsSection", () => {
  beforeEach(() => {
    putSettings.mockClear();
    resetSettings.mockClear();
    testConnection.mockClear();
    getRuns.mockClear();
    getRuns.mockResolvedValue([]);
  });

  it("says Not set up for the AI card when the provider is None, never a green Connected", async () => {
    renderSection({ "curator.provider": "none" });
    const card = screen.getByTestId("connection-llm");
    await act(async () => {});

    expect(within(card).getByText("Not set up")).toBeInTheDocument();
    expect(within(card).queryByText("Connected")).not.toBeInTheDocument();
    expect(within(card).getByText(/built-in picker\. Nothing to test/i)).toBeInTheDocument();
    expect(testConnection).not.toHaveBeenCalledWith("llm");
    expect(testConnection).not.toHaveBeenCalledWith("exa");
  });

  describe("the Webhook card", () => {
    const saved = {
      "notify.webhook.url": "•••••",
      "notify.webhook.auth_header_name": "Authorization",
      "notify.webhook.auth_header_value": "•••••",
    };

    it("never sends a message just because Settings was opened", async () => {
      // Every other card tests itself on load. This one's test POSTS A MESSAGE into the owner's channel.
      renderSection(saved);
      const card = screen.getByTestId("connection-notify");
      await act(async () => {});
      expect(testConnection).not.toHaveBeenCalledWith("notify");
      await userEvent.click(within(card).getByRole("button", { name: /Send a test/i }));
      await waitFor(() => expect(testConnection).toHaveBeenCalledWith("notify"));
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

    describe("the way on to Notifications", () => {
      const address = { "notify.webhook.url": "•••••" };
      const nextStep = () =>
        within(screen.getByTestId("connection-notify")).queryByRole("link", {
          name: /Notifications/i,
        });

      it("says nothing is sent yet while the switch is off", () => {
        renderSection({ ...address, "notify.webhook.enabled": false });
        const link = nextStep();
        expect(link?.getAttribute("href")).toBe("#notifications");
        expect(within(screen.getByTestId("connection-notify")).getByText(/Not sending yet/i)).toBeInTheDocument();
      });

      it("counts what it sends once it is on", () => {
        renderSection({
          ...address,
          "notify.webhook.enabled": true,
          "notify.webhook.events": ["run.failed", "privacy.exposure"],
        });
        expect(nextStep()?.getAttribute("href")).toBe("#notifications");
        expect(within(screen.getByTestId("connection-notify")).getByText(/Sends 2 kinds of alert/i)).toBeInTheDocument();
      });

      it("says when it is on with nothing ticked", () => {
        renderSection({ ...address, "notify.webhook.enabled": true, "notify.webhook.events": [] });
        expect(within(screen.getByTestId("connection-notify")).getByText(/nothing is ticked/i)).toBeInTheDocument();
      });

      it("appears as soon as an address is saved, not before", () => {
        const { refresh } = renderSection({});
        expect(nextStep()).toBeNull();
        refresh({ ...address });
        expect(nextStep()).not.toBeNull();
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
      expect(screen.getByTestId("connection-llm")).toBeInTheDocument();
      expect(screen.getByText("AI web search")).toBeInTheDocument();
    });

    it("shows only the chosen backend's fields", async () => {
      renderSection({ "llm_web.search_provider": "searxng" });
      const card = screen.getByTestId("connection-llm");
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
      const card = screen.getByTestId("connection-llm");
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
      const card = screen.getByTestId("connection-llm");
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

    it("disables None under Keenable — something must read the snippets", async () => {
      const card = await openWebSearchCard({
        "llm_web.search_provider": "keenable",
      });
      await expectGated(within(card).getByRole("button", { name: "None" }));
      expect(within(card).getByRole("button", { name: /Local/i })).toBeEnabled();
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
      const card = screen.getByTestId("connection-llm");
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
        screen.getByText(/SearXNG · http:\/\/searx.local:8080/),
      ).toBeInTheDocument();
    });

    async function openWebSearchCard(settings: Settings) {
      renderSection(settings);
      const card = screen.getByTestId("connection-llm");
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

    it("says Gemini won't refresh its picks, without blocking the choice", async () => {
      // Gemini issues no searches for this, but re-measured under the year-anchored prompt it
      // returned 12 of 12 titles from 2024+. The behaviour is real; "its picks are stale" was not.
      // So it stays selectable and the caveat is what it actually is.
      const card = await openWebSearchCard({
        "curator.provider": "google",
        "llm_web.search_provider": "native",
      });
      expect(within(card).getByText(/age with the model/i)).toBeInTheDocument();
      expect(
        within(card).getByRole("button", { name: "Gemini" }),
      ).toBeEnabled();
    });

    it("disables local models under native search — they have no search tool", async () => {
      const card = await openWebSearchCard({
        "llm_web.search_provider": "native",
      });
      await expectGated(within(card).getByRole("button", { name: /Local/i }));
      expect(
        within(card).getByRole("button", { name: "Claude" }),
      ).toBeEnabled();
    });

    it("disables None under SearXNG — something must read the snippets", async () => {
      const card = await openWebSearchCard({
        "llm_web.search_provider": "searxng",
      });
      await expectGated(within(card).getByRole("button", { name: "None" }));
      expect(
        within(card).getByRole("button", { name: /Local/i }),
      ).toBeEnabled();
    });

    it("enables every provider under Exa, None included", async () => {
      // Exa extracts titles itself, so an AI is genuinely optional — nothing here is off-limits.
      const card = await openWebSearchCard({
        "llm_web.search_provider": "exa",
      });
      for (const name of ["None", "Claude", "OpenAI", "Gemini"]) {
        expect(within(card).getByRole("button", { name })).toBeEnabled();
      }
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
        within(card).getByText(/needs an AI provider below/i),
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

    it("spells out why the selected provider can't be used, in text", async () => {
      // A button's tooltip shows on hover only, so a sighted keyboard user needs the reason rendered.
      const searx = await openWebSearchCard({
        "llm_web.search_provider": "searxng",
        "curator.provider": "none",
      });
      // The other copy is the button's own description, for a screen reader.
      expect(
        within(searx).getByText(/SearXNG returns raw pages/i, { ignore: ".sr-only" }),
      ).toBeInTheDocument();
    });

    it("says an AI is required under SearXNG once a usable one is picked", async () => {
      const searx = await openWebSearchCard({
        "llm_web.search_provider": "searxng",
        "curator.provider": "anthropic",
      });
      expect(within(searx).getByText(/^Required:/)).toBeInTheDocument();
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
    const card = screen.getByTestId("connection-llm");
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
    const card = screen.getByTestId("connection-llm");
    expect(
      await within(card).findByText(/Last run: 46 web searches/),
    ).toBeInTheDocument();
    // The count alone reads as broken — it is far below "people x titles" and swings run to run.
    // The cache is the reason, and this line is the only place the owner is told their picks can
    // trail a new release. Asserted separately because the count regex above is unanchored and
    // matched happily when this sentence did not exist at all.
    expect(
      await within(card).findByText(
        /results cached for 7 days/,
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
    const card = screen.getByTestId("connection-llm");
    // Settle the runs query first. Asserting straight away passed whatever the component did,
    // because the note cannot be on screen before the data it renders has arrived.
    await waitFor(() => expect(client.getQueryState(queryKeys.runs)?.status).toBe("success"));
    expect(within(card).queryByText(/Last run:/)).not.toBeInTheDocument();
  });

  it("omits the Exa usage note when a key is saved but no run has finished yet", async () => {
    // Fresh install: key configured, but nothing has run — no count to show, so no note.
    getRuns.mockResolvedValue([]);
    const { client } = renderSection({ "exa.apikey": "•••••" });
    const card = screen.getByTestId("connection-llm");
    // Let the runs query settle so a late-arriving footnote would have rendered.
    await waitFor(() => expect(client.getQueryState(queryKeys.runs)?.status).toBe("success"));
    expect(within(card).queryByText(/Last run:/)).not.toBeInTheDocument();
  });
});
