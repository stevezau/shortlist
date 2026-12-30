import { QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  ConnectionCard,
  type ConnectionField,
} from "@/components/connection-card";
import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import type { Settings } from "@/lib/types";
import { testClient } from "@/test/support/render-app";

const { putSettings, resetSettings, testConnection, getCuratorModels } = vi.hoisted(() => ({
  putSettings: vi.fn((values: Settings) => Promise.resolve(values)),
  resetSettings: vi.fn((_keys: string[]) => Promise.resolve({} as Settings)),
  testConnection: vi.fn((_service: string) => Promise.resolve({ ok: true, message: "ok" })),
  getCuratorModels: vi.fn((_params: object) =>
    Promise.resolve({ provider: "anthropic", models: [] as string[] }),
  ),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      putSettings: (values: Settings) => putSettings(values),
      resetSettings: (keys: string[]) => resetSettings(keys),
      testConnection: (service: string) => testConnection(service),
      getCuratorModels: (params: object) => getCuratorModels(params),
    },
  };
});

function renderCard(settings: Settings, fields: ConnectionField[]) {
  const client = testClient();
  render(
    <QueryClientProvider client={client}>
      <ConnectionCard
        service="tmdb"
        title="TMDB"
        purpose="Finds similar titles."
        glyph={<span>logo</span>}
        settings={settings}
        summary={settings["tmdb.apikey"] ? "API key saved" : ""}
        fields={fields}
      />
    </QueryClientProvider>,
  );
}

/** The AI curator card, whose "model" field drives the model dropdown fetch. */
function renderCuratorCard(settings: Settings) {
  const client = testClient();
  return render(
    <QueryClientProvider client={client}>
      <ConnectionCard
        service="llm"
        title="AI curator"
        purpose="Picks each row's titles."
        glyph={<span>logo</span>}
        settings={settings}
        summary="Claude"
        fields={[
          {
            key: "curator.provider",
            label: "Provider",
            kind: "select",
            options: [
              { value: "anthropic", label: "Claude" },
              { value: "none", label: "None" },
            ],
          },
          {
            key: "curator.model",
            label: "Model",
            kind: "model",
            showIf: (v) => v["curator.provider"] !== "none",
          },
          // The real card has a key field; the model fetch is gated on its (entered) value.
          {
            key: "curator.api_key",
            label: "API key",
            kind: "password",
            showIf: (v) => v["curator.provider"] !== "none",
          },
        ]}
      />
    </QueryClientProvider>,
  );
}

describe("ConnectionCard", () => {
  beforeEach(() => {
    putSettings.mockClear();
    resetSettings.mockClear();
    testConnection.mockClear();
    getCuratorModels.mockClear();
  });

  it("auto-tests a configured connection on mount so its status shows without a click", async () => {
    renderCard({ "tmdb.apikey": "•••••" }, [
      { key: "tmdb.apikey", label: "API key", kind: "password" },
    ]);
    await waitFor(() => expect(testConnection).toHaveBeenCalledTimes(1));
    expect(await screen.findByText("Connected")).toBeInTheDocument();
  });

  it("does not auto-test a connection that isn't set up", async () => {
    renderCard({}, [
      { key: "tmdb.apikey", label: "API key", kind: "password" },
    ]);
    // "Set up" is on screen, so the card has rendered; the mount-time test would have fired by now.
    await screen.findByRole("button", { name: /Set up/i });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 0));
    });
    expect(testConnection).not.toHaveBeenCalled();
  });

  it("offers 'Set up' when nothing is configured, and saves the typed value", async () => {
    renderCard({}, [
      { key: "tmdb.apikey", label: "API key", kind: "password" },
    ]);
    await userEvent.click(screen.getByRole("button", { name: /Set up/i }));
    await userEvent.type(screen.getByLabelText("API key"), "abc123");
    await userEvent.click(screen.getByRole("button", { name: /^Save$/i }));

    expect(putSettings).toHaveBeenCalledTimes(1);
    expect(putSettings.mock.calls[0]?.[0]).toEqual({ "tmdb.apikey": "abc123" });
  });

  it("puts a cost on its own badge when you go to set it up, instead of burying it mid-paragraph", async () => {
    // Trakt's copy read as one five-line block, and "needs a paid VIP subscription" sat in the
    // middle of it — so people went looking for a key they could not create (issue #73). The thing
    // that stops you has to be the thing you see first — when you go to set it up. On the idle row
    // it read as a warning about a service nobody had even started on.
    render(
      <QueryClientProvider client={testClient()}>
        <ConnectionCard
          service="trakt"
          title="Trakt"
          requires="Needs paid Trakt VIP"
          purpose="Trakt is a site where people log what they watch."
          glyph={<span>logo</span>}
          settings={{}}
          summary=""
          fields={[
            { key: "trakt.client_id", label: "API key", kind: "password" },
          ]}
        />
      </QueryClientProvider>,
    );

    expect(screen.queryByText("Needs paid Trakt VIP")).toBeNull();
    expect(screen.getByText("Not set up")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Set up" }));
    expect(screen.getByText("Needs paid Trakt VIP")).toBeInTheDocument();
    // ...and it is a separate element from the description, not one run-on string.
    expect(
      screen.getByText(/Trakt is a site where people log/),
    ).not.toHaveTextContent("Needs paid Trakt VIP");
  });

  it("warns about a connection Shortlist cannot run without", async () => {
    render(
      <QueryClientProvider client={testClient()}>
        <ConnectionCard
          service="tmdb"
          title="TMDB"
          need="required"
          purpose="The catalogue Shortlist looks titles up in."
          glyph={<span>logo</span>}
          settings={{}}
          summary=""
          fields={[{ key: "tmdb.apikey", label: "API key", kind: "password" }]}
        />
      </QueryClientProvider>,
    );

    expect(screen.getByText("Not set up")).toHaveClass("text-warning");
  });

  it("re-tests a REPLACED key, not just a first-time one", async () => {
    // The auto-test fires once per mount, so an already-configured card had already used it up by
    // the time someone edits it. Saving a new key then left the status dot showing the OLD key's
    // green — worst exactly when it matters, because the reason people retype a key is that the
    // previous one stopped working (a lapsed Trakt VIP, a rotated token). Issue #73.
    renderCard({ "tmdb.apikey": "•••••" }, [
      { key: "tmdb.apikey", label: "API key", kind: "password" },
    ]);
    await waitFor(() => expect(testConnection).toHaveBeenCalledTimes(1)); // the on-open auto-test

    await userEvent.click(screen.getByRole("button", { name: /Edit/i }));
    await userEvent.type(screen.getByLabelText("API key"), "a-brand-new-key");
    await userEvent.click(screen.getByRole("button", { name: /^Save$/i }));

    await waitFor(() => expect(testConnection).toHaveBeenCalledTimes(2));
  });

  it("skips an unchanged redacted secret so a save doesn't overwrite it", async () => {
    renderCard({ "tmdb.apikey": "•••••" }, [
      { key: "tmdb.apikey", label: "API key", kind: "password" },
    ]);
    await userEvent.click(screen.getByRole("button", { name: /Edit/i }));
    // The redacted placeholder left untouched is nothing to save, so the server keeps the existing key.
    expect(screen.getByRole("button", { name: /^Save$/i })).toBeDisabled();
  });

  it("does not wipe a saved secret when the field is focused but not retyped", async () => {
    // Regression: focusing a password clears its dots; saving without typing must be a no-op, never
    // an empty-string overwrite of the live secret.
    renderCard({ "tmdb.apikey": "•••••" }, [
      { key: "tmdb.apikey", label: "API key", kind: "password" },
    ]);
    await userEvent.click(screen.getByRole("button", { name: /Edit/i }));
    await userEvent.click(screen.getByLabelText("API key")); // focus → clears the placeholder
    await userEvent.tab(); // blur without typing

    expect(screen.getByRole("button", { name: /^Save$/i })).toBeDisabled(); // the secret key is left untouched
  });

  it("shows a provider-specific 'Get a key' link that follows the selected option", async () => {
    // Mirrors the AI curator card: the key field's helpUrl is a function of the current values, so
    // the link points at whichever provider is picked.
    renderCard({}, [
      {
        key: "provider",
        label: "Provider",
        kind: "select",
        options: [
          { value: "anthropic", label: "Claude" },
          { value: "openai", label: "OpenAI" },
        ],
      },
      {
        key: "api_key",
        label: "API key",
        kind: "password",
        helpUrl: (v) =>
          v.provider === "openai"
            ? "https://platform.openai.com/api-keys"
            : "https://console.anthropic.com/settings/keys",
      },
    ]);
    await userEvent.click(screen.getByRole("button", { name: /Set up/i }));

    // Defaults to the first provider's key page…
    expect(screen.getByRole("link", { name: /get a key/i })).toHaveAttribute(
      "href",
      "https://console.anthropic.com/settings/keys",
    );

    // …and follows the switch to the other provider.
    await userEvent.click(screen.getByRole("button", { name: "OpenAI" }));
    expect(screen.getByRole("link", { name: /get a key/i })).toHaveAttribute(
      "href",
      "https://platform.openai.com/api-keys",
    );
  });

  it("lists the provider's models in a real dropdown and saves the chosen one", async () => {
    // The AI curator "model" field is a native <select> (role combobox), so the models are a visible
    // dropdown — not a plain text box. Picking one saves it.
    getCuratorModels.mockResolvedValue({
      provider: "anthropic",
      models: ["claude-haiku-4-5", "claude-sonnet-5"],
    });
    renderCuratorCard({
      "curator.provider": "anthropic",
      "curator.api_key": "•••••",
    });

    await userEvent.click(screen.getByRole("button", { name: /Edit/i }));
    const select = screen.getByLabelText("Model") as HTMLSelectElement;
    expect(select.tagName).toBe("SELECT");

    // The provider's models are real <option>s in the dropdown once the fetch resolves.
    await waitFor(() =>
      expect(
        within(select).getByRole("option", { name: "claude-sonnet-5" }),
      ).toBeInTheDocument(),
    );
    expect(
      within(select).getByRole("option", { name: "claude-haiku-4-5" }),
    ).toBeInTheDocument();

    // Choosing one from the dropdown saves exactly it.
    await userEvent.selectOptions(select, "claude-sonnet-5");
    await userEvent.click(screen.getByRole("button", { name: /^Save$/i }));
    expect(putSettings.mock.calls[0]?.[0]).toMatchObject({
      "curator.model": "claude-sonnet-5",
    });
  });

  it("offers a 'Custom…' option that reveals a box for any model id (the override)", async () => {
    getCuratorModels.mockResolvedValue({
      provider: "anthropic",
      models: ["claude-haiku-4-5", "claude-sonnet-5"],
    });
    renderCuratorCard({
      "curator.provider": "anthropic",
      "curator.api_key": "•••••",
    });

    await userEvent.click(screen.getByRole("button", { name: /Edit/i }));
    const select = screen.getByLabelText("Model") as HTMLSelectElement;
    await waitFor(() =>
      expect(
        within(select).getByRole("option", { name: "Custom…" }),
      ).toBeInTheDocument(),
    );

    // No free-text box until the owner asks for one…
    expect(
      screen.queryByPlaceholderText(/claude-sonnet-5/),
    ).not.toBeInTheDocument();
    await userEvent.selectOptions(select, "__custom__");
    // …then Custom… reveals it, and a typed id the list never offered still saves.
    const box = screen.getByPlaceholderText(/claude-sonnet-5/);
    await userEvent.type(box, "claude-opus-4-8");
    await userEvent.click(screen.getByRole("button", { name: /^Save$/i }));
    expect(putSettings.mock.calls[0]?.[0]).toMatchObject({
      "curator.model": "claude-opus-4-8",
    });
  });

  it("keeps a saved custom model visible as the selected option", async () => {
    // A model the provider doesn't list (a custom id already saved) must still show as selected — it
    // is offered as its own option rather than silently dropped.
    getCuratorModels.mockResolvedValue({
      provider: "anthropic",
      models: ["claude-haiku-4-5", "claude-sonnet-5"],
    });
    renderCuratorCard({
      "curator.provider": "anthropic",
      "curator.api_key": "•••••",
      "curator.model": "my-proxy/some-model",
    });

    await userEvent.click(screen.getByRole("button", { name: /Edit/i }));
    const select = screen.getByLabelText("Model") as HTMLSelectElement;
    await waitFor(() => expect(select.value).toBe("my-proxy/some-model"));
    expect(
      within(select).getByRole("option", { name: "my-proxy/some-model" }),
    ).toBeInTheDocument();
  });

  it("does not fetch curator models for a card without a model field", async () => {
    // Every connection card mounts ConnectionCard; only the AI curator has a model field. The
    // models query must stay dormant for the others (no wasted request, no key probe).
    renderCard({ "tmdb.apikey": "•••••" }, [
      { key: "tmdb.apikey", label: "API key", kind: "password" },
    ]);
    await userEvent.click(screen.getByRole("button", { name: /Edit/i }));
    // The edit panel is open, so the models query has had its chance to be enabled.
    await screen.findByRole("button", { name: /^Save$/i });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 0));
    });
    expect(getCuratorModels).not.toHaveBeenCalled();
  });

  it("does not fetch curator models when the provider is 'none'", async () => {
    // 'none' is heuristic mode — no provider to list models from. The `provider !== "none"` clause
    // is load-bearing ("none" is a truthy string), so guard against a regression that drops it.
    renderCuratorCard({
      "curator.provider": "none",
      "curator.api_key": "•••••",
    });
    await userEvent.click(screen.getByRole("button", { name: /Edit/i }));
    // The edit panel is open, so the models query has had its chance to be enabled.
    await screen.findByRole("button", { name: /^Save$/i });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 0));
    });
    expect(getCuratorModels).not.toHaveBeenCalled();
  });

  it("does not fetch curator models until a key is saved", async () => {
    // Mirrors the setup wizard: the endpoint reads the saved key server-side, so listing before one
    // is on file just wastes a request the server can't answer. Free-text entry still works.
    renderCuratorCard({ "curator.provider": "anthropic" });
    await userEvent.click(screen.getByRole("button", { name: /Edit/i }));
    // The edit panel is open, so the models query has had its chance to be enabled.
    await screen.findByRole("button", { name: /^Save$/i });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 0));
    });
    expect(getCuratorModels).not.toHaveBeenCalled();
  });

  it("removes a connection from the idle card, behind a two-tap confirm", async () => {
    // Offered on the idle card, not inside Edit, and only after confirming, so a single click can't wipe a live connection.
    renderCard({ "tmdb.apikey": "•••••" }, [
      { key: "tmdb.apikey", label: "API key", kind: "password" },
    ]);
    await userEvent.click(
      screen.getByRole("button", { name: /Remove TMDB connection/i }),
    );
    // First tap only reveals the confirm — nothing removed yet.
    expect(resetSettings).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: /^Remove$/i }));
    expect(resetSettings.mock.calls).toEqual([[["tmdb.apikey"]]]);
    expect(putSettings).not.toHaveBeenCalled();
  });

  it("does not offer Remove on an unconfigured connection", () => {
    renderCard({}, [
      { key: "tmdb.apikey", label: "API key", kind: "password" },
    ]);
    expect(
      screen.queryByRole("button", { name: /Remove TMDB connection/i }),
    ).not.toBeInTheDocument();
  });
});

const providerFields: ConnectionField[] = [
  {
    key: "curator.provider",
    label: "Provider",
    kind: "select",
    options: [
      { value: "anthropic", label: "Claude" },
      { value: "openai_compatible", label: "My server" },
    ],
    resets: ["curator.model", "curator.api_key"],
  },
  { key: "curator.model", label: "Model", kind: "model" },
  { key: "curator.api_key", label: "API key", kind: "password" },
  { key: "curator.openai_base_url", label: "Server URL", kind: "text" },
];

function providerCard(settings: Settings, service: "llm" | "exa" = "llm", client = testClient()) {
  return (
    <QueryClientProvider client={client}>
      <ConnectionCard
        service={service}
        title="AI"
        purpose="Picks titles."
        glyph={<span>logo</span>}
        settings={settings}
        summary="Claude"
        fields={providerFields}
      />
    </QueryClientProvider>
  );
}

const claudeWithKey = { "curator.provider": "anthropic", "curator.api_key": "•••••" };

describe("a saved key when the provider changes", () => {
  beforeEach(() => {
    putSettings.mockClear();
    testConnection.mockClear();
    getCuratorModels.mockClear();
  });

  const edit = async () => userEvent.click(screen.getByRole("button", { name: "Edit" }));

  it("is removed on Save when no new key is typed, so the new provider never receives it", async () => {
    render(providerCard(claudeWithKey));
    await edit();
    await userEvent.click(screen.getByRole("button", { name: "My server" }));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));

    expect(putSettings.mock.calls[0]?.[0]).toMatchObject({
      "curator.provider": "openai_compatible",
      "curator.api_key": "",
    });
  });

  it("does not show its dots for the new provider", async () => {
    render(providerCard(claudeWithKey));
    await edit();
    await userEvent.click(screen.getByRole("button", { name: "My server" }));
    await userEvent.click(screen.getByLabelText("API key"));
    await userEvent.tab();

    expect(screen.getByLabelText("API key")).toHaveValue("");
  });

  it("is kept when the owner switches back before saving", async () => {
    render(providerCard(claudeWithKey));
    await edit();
    await userEvent.click(screen.getByRole("button", { name: "My server" }));
    await userEvent.click(screen.getByRole("button", { name: "Claude" }));
    expect(screen.getByLabelText("API key")).toHaveValue("•••••");
    // Back to what is on file, so there is nothing to save and the key is left alone.
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  });

  it("is not sent to a newly typed server URL to list its models", async () => {
    render(providerCard(claudeWithKey));
    await edit();
    await userEvent.click(screen.getByRole("button", { name: "My server" }));
    await userEvent.type(screen.getByLabelText("Server URL"), "http://model-box:8080");
    // Past the card's debounce, so a lookup that was going to happen has happened.
    await act(async () => {
      await new Promise((r) => setTimeout(r, 700));
    });

    expect(getCuratorModels).not.toHaveBeenCalledWith(
      expect.objectContaining({ provider: "openai_compatible" }),
    );
  });
});

describe("removing a connection that has choices", () => {
  beforeEach(() => resetSettings.mockClear());

  it("resets every one of the card's settings, choices included", async () => {
    render(providerCard({ ...claudeWithKey, "curator.openai_base_url": "http://model-box:8080" }));
    await userEvent.click(screen.getByRole("button", { name: "Remove AI connection" }));
    await userEvent.click(screen.getByRole("button", { name: "Remove" }));

    expect(resetSettings.mock.calls).toEqual([
      [["curator.provider", "curator.model", "curator.api_key", "curator.openai_base_url"]],
    ]);
  });
});

describe("testing after a save that changes the service", () => {
  beforeEach(() => testConnection.mockClear());

  it("tests the newly saved backend once the settings show it, never the old one again", async () => {
    const client = testClient();
    const view = render(providerCard(claudeWithKey, "llm", client));
    await waitFor(() => expect(testConnection).toHaveBeenCalledTimes(1));

    await userEvent.click(screen.getByRole("button", { name: "Edit" }));
    await userEvent.click(screen.getByRole("button", { name: "My server" }));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    // The editor closes before the settings have refreshed.
    await screen.findByRole("button", { name: "Edit" });
    expect(testConnection).toHaveBeenCalledTimes(1);

    view.rerender(
      providerCard({ "curator.provider": "openai_compatible", "curator.api_key": "" }, "exa", client),
    );

    await waitFor(() => expect(testConnection).toHaveBeenCalledTimes(2));
    expect(testConnection).toHaveBeenLastCalledWith("exa");
  });
});

describe("ConnectionCard when the service or the server fails", () => {
  const key: ConnectionField[] = [{ key: "tmdb.apikey", label: "API key", kind: "password" }];
  const saved = { "tmdb.apikey": "•••••" };

  beforeEach(() => {
    testConnection.mockReset();
    testConnection.mockResolvedValue({ ok: true, message: "ok" });
    putSettings.mockReset();
    putSettings.mockImplementation((values: Settings) => Promise.resolve(values));
  });

  it("says the connection failed, and why in the server's own words, when the service does not answer", async () => {
    const message = "TMDB didn't answer. Check the connection, then test it again.";
    testConnection.mockResolvedValue({ ok: false, message });
    renderCard(saved, key);

    expect(await screen.findByText("Connection failed")).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent(message);
    expect(screen.queryByText("Connected")).not.toBeInTheDocument();
  });

  it("says the connection failed when the test request itself is rejected", async () => {
    testConnection.mockRejectedValue(new ApiError(500, "The database is locked."));
    renderCard(saved, key);

    expect(await screen.findByText("Connection failed")).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("The database is locked.");
    expect(screen.queryByText("Connected")).not.toBeInTheDocument();
  });

  it("keeps the editor open with what was typed when the save fails", async () => {
    putSettings.mockRejectedValue(new ApiError(500, "The database is locked."));
    renderCard(saved, key);
    await userEvent.click(screen.getByRole("button", { name: "Edit" }));
    await userEvent.type(screen.getByLabelText("API key"), "made-up-key");

    await userEvent.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("The database is locked.")).toBeInTheDocument();
    expect(screen.getByLabelText("API key")).toHaveValue("made-up-key");
  });

  it("does not show a failed save's error under the Remove confirm later", async () => {
    putSettings.mockRejectedValue(new ApiError(500, "The database is locked."));
    renderCard(saved, key);
    await userEvent.click(screen.getByRole("button", { name: "Edit" }));
    await userEvent.type(screen.getByLabelText("API key"), "made-up-key");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("The database is locked.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));

    await userEvent.click(screen.getByRole("button", { name: "Remove TMDB connection" }));

    expect(screen.getByRole("button", { name: "Remove" })).toBeInTheDocument();
    expect(screen.queryByText("The database is locked.")).not.toBeInTheDocument();
  });

  it("names a choice with a caption, never a label pointing at no control", async () => {
    renderCard({}, [
      { key: "curator.provider", label: "Provider", kind: "select", options: [{ value: "none", label: "None" }] },
    ]);
    await userEvent.click(screen.getByRole("button", { name: "Set up" }));

    expect(screen.getByText("Provider", { selector: "span" })).toBeInTheDocument();
    expect(document.querySelector("label")).toBeNull();
  });

  it("says why a removal failed", async () => {
    resetSettings.mockRejectedValueOnce(new ApiError(500, "The database is locked."));
    renderCard(saved, key);
    await userEvent.click(screen.getByRole("button", { name: "Remove TMDB connection" }));

    await userEvent.click(screen.getByRole("button", { name: "Remove" }));

    expect(await screen.findByText("The database is locked.")).toBeInTheDocument();
  });
});

describe("ConnectionCard — a saved AI key and the server address", () => {
  const settings = {
    "curator.provider": "openai_compatible",
    "curator.api_key": "•••••",
    "curator.openai_base_url": "http://gateway.test",
  };
  const fields: ConnectionField[] = [
    { key: "curator.api_key", label: "API key", kind: "password" },
    { key: "curator.openai_base_url", label: "Server URL", kind: "text" },
  ];
  const warning = /server address changed, so enter the API key again/i;

  beforeEach(() => putSettings.mockClear());

  it("stops showing the key as saved once the address changes", async () => {
    renderCard({ ...settings, "tmdb.apikey": "•••••" }, [
      { key: "curator.provider", label: "Provider", kind: "select", options: [] },
      ...fields,
    ]);
    await userEvent.click(screen.getByRole("button", { name: /Edit/i }));
    const url = screen.getByLabelText("Server URL");

    await userEvent.type(url, "/");
    expect(screen.getByLabelText("API key")).toHaveValue("•••••");
    expect(screen.queryByText(warning)).not.toBeInTheDocument();

    await userEvent.type(url, "v1");
    expect(screen.getByLabelText("API key")).toHaveValue("");
    expect(screen.getByText(warning)).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: /^Save$/i }));
    expect(putSettings.mock.calls[0]?.[0]).not.toHaveProperty(["curator.api_key"]);
  });
});

describe("ConnectionCard status", () => {
  const fields: ConnectionField[] = [{ key: "tmdb.apikey", label: "API key", kind: "password" }];
  const card = () =>
    render(
      <QueryClientProvider client={testClient()}>
        <ConnectionCard
          service="tmdb"
          title="TMDB"
          purpose="The catalogue Shortlist looks titles up in."
          glyph={<span>logo</span>}
          settings={{ "tmdb.apikey": "•••••" }}
          summary=""
          isSetUp
          fields={fields}
        />
      </QueryClientProvider>,
    );

  it("says a failed check, and why, on a service with no line of its own", async () => {
    testConnection.mockResolvedValueOnce({ ok: false, message: "TMDB rejected the key" });
    card();
    expect(await screen.findByText("Connection failed")).toBeInTheDocument();
    expect(screen.getByText("TMDB rejected the key")).toBeInTheDocument();
    expect(screen.getByText("The catalogue Shortlist looks titles up in.")).toBeInTheDocument();
  });

  it("says what a connected service is for, above its address, until it is edited", async () => {
    renderCard({ "tmdb.apikey": "•••••" }, fields);

    const purpose = screen.getByText("Finds similar titles.");
    const summary = screen.getByText("API key saved");
    expect(purpose.compareDocumentPosition(summary) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    await userEvent.click(screen.getByRole("button", { name: "Edit" }));
    expect(screen.queryByText("Finds similar titles.")).not.toBeInTheDocument();
  });

  it("says a pressed test once, in the server's words", async () => {
    testConnection.mockResolvedValue({ ok: true, message: "TMDB key works" });
    card();
    await userEvent.click(await screen.findByRole("button", { name: /^Test$/ }));
    expect(await screen.findByText("TMDB key works")).toBeInTheDocument();
    expect(screen.queryByText("Connected")).not.toBeInTheDocument();
  });
});

describe("ConnectionCard Save", () => {
  it("is off until something differs from what is saved", async () => {
    renderCard({}, [{ key: "tmdb.apikey", label: "API key", kind: "password" }]);
    await userEvent.click(screen.getByRole("button", { name: "Set up" }));
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    await userEvent.type(screen.getByLabelText("API key"), "abc");
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
  });
});
