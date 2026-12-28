import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { queryKeys } from "@/lib/queries";
import type { Settings } from "@/lib/types";
import type { CuratorProvider } from "@/lib/wizard";
import { StepCurator } from "@/pages/setup/step-curator";

const { getSettings, putSettings, testConnection, getCuratorModels, getChatGpt } =
  vi.hoisted(() => ({
    getSettings: vi.fn(() => Promise.resolve({} as Settings)),
    putSettings: vi.fn((v: Settings) => Promise.resolve(v)),
    testConnection: vi.fn((_service: string) =>
      Promise.resolve({ ok: true, message: "ok" }),
    ),
    getCuratorModels: vi.fn((_body: unknown) =>
      Promise.resolve({ provider: "openai_compatible", models: [], availability: "available" }),
    ),
    getChatGpt: vi.fn(() => Promise.resolve({ status: "signed_out", email: "", model: "", background: false })),
  }));

vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof ApiModule>()),
  api: {
    getSettings: () => getSettings(),
    putSettings: (v: Settings) => putSettings(v),
    testConnection: (service: string) => testConnection(service),
    getCuratorModels: (body: unknown) => getCuratorModels(body),
    getChatGpt: () => getChatGpt(),
    getChatGptModels: () => Promise.resolve([]),
  },
}));

function renderStep(
  provider: CuratorProvider | undefined,
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } }),
  ready = false,
) {
  const update = vi.fn();
  const view = render(
    <QueryClientProvider client={client}>
      <StepCurator
        data={{ curator_provider: provider, curator_ready: ready }}
        update={update}
        next={vi.fn()}
        complete={vi.fn()}
      />
    </QueryClientProvider>,
  );
  return { update, client, unmount: view.unmount };
}

describe("StepCurator", () => {
  beforeEach(() => {
    getSettings.mockClear();
    putSettings.mockClear();
    testConnection.mockClear();
  });

  it("says what None leaves out, and offers the ChatGPT plan", async () => {
    renderStep("none");

    expect(await screen.findByText(/With no AI connected, Ask Shortlist can’t answer/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Continue with ChatGPT" })).toBeInTheDocument();
  });

  it("does not say None leaves anything out once a ChatGPT plan is connected", async () => {
    getChatGpt.mockResolvedValueOnce({ status: "connected", email: "", model: "", background: false });
    renderStep("none");

    expect(await screen.findByText("Using ChatGPT plan")).toBeInTheDocument();
    expect(screen.queryByText(/With no AI connected/)).not.toBeInTheDocument();
  });

  it("offers an API key field for a local/OpenAI-compatible server", async () => {
    // Issue #88: the wizard hid the key entirely, so a hosted gateway that speaks the same API
    // (ollama.com cloud, OpenRouter) could not be configured here at all — and since step 3's Next
    // gate needs a PASSING test, its inevitable 401 stranded the owner on this step.
    renderStep("openai_compatible");

    const key = await screen.findByLabelText(/API key \(optional\)/i);
    expect(key).toHaveAttribute("type", "password");
    expect(screen.getByLabelText(/Server URL/i)).toBeInTheDocument();
  });

  it("saves the key a hosted gateway needs alongside the server URL", async () => {
    renderStep("openai_compatible");

    const url = await screen.findByLabelText(/Server URL/i);
    await userEvent.clear(url);
    await userEvent.type(url, "https://ollama.com");
    await userEvent.type(
      screen.getByLabelText(/API key \(optional\)/i),
      "sk-cloud-key",
    );
    await userEvent.click(screen.getByRole("button", { name: /Save & test/i }));

    await waitFor(() => expect(putSettings).toHaveBeenCalled());
    expect(putSettings).toHaveBeenCalledWith(
      expect.objectContaining({
        "curator.provider": "openai_compatible",
        "curator.openai_base_url": "https://ollama.com",
        "curator.api_key": "sk-cloud-key",
      }),
    );
  });

  it("still lets a keyless local server save with the key box left blank", async () => {
    renderStep("openai_compatible");

    // The gate is `needsKey`, NOT "the field is on screen" — a box nobody has to fill must not
    // disable the only button on the step for every Ollama user.
    const save = await screen.findByRole("button", { name: /Save & test/i });
    expect(save).toBeEnabled();
    await userEvent.click(save);

    await waitFor(() => expect(putSettings).toHaveBeenCalled());
    expect(putSettings).toHaveBeenCalledWith(
      expect.objectContaining({
        "curator.provider": "openai_compatible",
        "curator.api_key": "",
      }),
    );
  });

  it("keeps a required key required: Anthropic cannot save with an empty key", async () => {
    renderStep("anthropic");

    expect(
      await screen.findByRole("button", { name: /Save & test/i }),
    ).toBeDisabled();
    expect(screen.getByLabelText(/Claude API key/i)).toBeInTheDocument();
  });

  it("seeds the server URL from the setting this step actually saves", async () => {
    // The step writes `curator.openai_base_url` but used to re-read an older key, so a
    // Back/Next round trip silently reset a saved URL to the localhost placeholder.
    getSettings.mockResolvedValueOnce({
      "curator.provider": "openai_compatible",
      "curator.openai_base_url": "http://gpu-box:8080/v1",
    } as Settings);
    renderStep("openai_compatible");

    await waitFor(() =>
      expect(screen.getByLabelText(/Server URL/i)).toHaveValue(
        "http://gpu-box:8080/v1",
      ),
    );
  });

  it("preselects None when nothing is chosen and nothing but the default is saved", async () => {
    const { update } = renderStep(undefined);
    await waitFor(() =>
      expect(update).toHaveBeenCalledWith({ curator_provider: "none", curator_ready: true }),
    );
  });

  it("leaves an already-saved provider alone", async () => {
    getSettings.mockResolvedValueOnce({ "curator.provider": "anthropic" } as Settings);
    const { update, client } = renderStep(undefined);
    await screen.findByRole("button", { name: /None/ });
    // The settings have arrived, so the effect that would (wrongly) overwrite the saved provider
    // has had its data; the flush lets it run before the absence is checked.
    await waitFor(() => expect(client.getQueryState(queryKeys.settings)?.status).toBe("success"));
    await act(async () => {});
    expect(update).not.toHaveBeenCalled();
  });
});

describe("StepCurator — what is saved and what stays open", () => {
  const stored = (values: Settings) => getSettings.mockImplementation(() => Promise.resolve(values));

  beforeEach(() => {
    getSettings.mockReset().mockImplementation(() => Promise.resolve({} as Settings));
    putSettings.mockClear();
    testConnection.mockClear();
    getCuratorModels.mockReset().mockResolvedValue({ provider: "openai_compatible", models: [], availability: "available" });
  });

  async function pickCustomModel(name: string) {
    await userEvent.selectOptions(screen.getByLabelText("Model"), "__custom__");
    await userEvent.type(screen.getByLabelText("Custom model id"), name);
  }

  it("says so when the server answers that the models couldn't be listed", async () => {
    getCuratorModels.mockResolvedValue({ provider: "openai_compatible", models: [], availability: "unavailable" });
    renderStep("openai_compatible");

    await userEvent.type(await screen.findByLabelText(/Server URL/i), "http://ollama.test:11434");

    expect(await screen.findByRole("option", { name: "Couldn't list models" })).toBeInTheDocument();
  });

  it("shows one error for a refused key, not a second one about the model list", async () => {
    getCuratorModels.mockResolvedValue({ provider: "anthropic", models: [], availability: "unavailable" });
    testConnection.mockResolvedValueOnce({ ok: false, message: "Claude refused the key. Check it, then test it again." });
    renderStep("anthropic");
    await userEvent.type(await screen.findByLabelText("Claude API key"), "sk-wrong");
    expect(await screen.findByText(/load the model list/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Save & test" }));

    expect(await screen.findByText(/Claude refused the key/)).toBeInTheDocument();
    expect(screen.queryByText(/load the model list/)).not.toBeInTheDocument();
  });

  it("saves the model picked for a local server", async () => {
    renderStep("openai_compatible");

    await screen.findByLabelText(/Server URL/i);
    await pickCustomModel("llama-local");
    await userEvent.click(screen.getByRole("button", { name: /Save & test/i }));

    await waitFor(() =>
      expect(putSettings).toHaveBeenCalledWith(expect.objectContaining({ "curator.model": "llama-local" })),
    );
  });

  it("clears the model of the provider saved before when a local server has none picked", async () => {
    stored({ "curator.provider": "anthropic", "curator.model": "claude-haiku-4-5" } as Settings);
    const { client } = renderStep("openai_compatible");
    await waitFor(() => expect(client.getQueryState(queryKeys.settings)?.status).toBe("success"));

    await userEvent.click(screen.getByRole("button", { name: /Save & test/i }));

    await waitFor(() =>
      expect(putSettings).toHaveBeenCalledWith(expect.objectContaining({ "curator.model": "" })),
    );
  });

  it.each([
    ["server URL", () => userEvent.type(screen.getByLabelText(/Server URL/i), "1")],
    ["API key", () => userEvent.type(screen.getByLabelText(/API key \(optional\)/i), "x")],
    ["model", () => pickCustomModel("other")],
  ])("closes Next and drops the old result when the %s is edited after a passing test", async (_, edit) => {
    const { update } = renderStep("openai_compatible", undefined, true);
    await userEvent.click(await screen.findByRole("button", { name: /Save & test/i }));
    expect(await screen.findByText("ok")).toBeInTheDocument();
    update.mockClear();

    await edit();

    expect(update).toHaveBeenCalledWith({ curator_ready: false });
    expect(screen.queryByText("ok")).not.toBeInTheDocument();
  });

  it.each([
    ["passes", true],
    ["fails", false],
  ])("opens Next only if the test %s", async (_, ok) => {
    testConnection.mockResolvedValueOnce({ ok, message: "answered" });
    const { update } = renderStep("openai_compatible");

    await userEvent.click(await screen.findByRole("button", { name: /Save & test/i }));

    await screen.findByText("answered");
    expect(update).toHaveBeenLastCalledWith({ curator_ready: ok });
  });

  it("drops the saved key's mask when another provider is picked", async () => {
    stored({ "curator.provider": "anthropic", "curator.api_key": "•••••" } as Settings);
    renderStep("anthropic");
    await waitFor(() => expect(screen.getByLabelText(/API key/i)).toHaveValue("•••••"));

    await userEvent.click(screen.getByText("OpenAI", { exact: true }));

    expect(screen.getByLabelText(/API key/i)).toHaveValue("");
    expect(screen.getByRole("button", { name: /Save & test/i })).toBeDisabled();
  });

  it("lists a newly picked server's models without the key saved for another provider", async () => {
    stored({ "curator.provider": "anthropic", "curator.api_key": "•••••" } as Settings);
    getCuratorModels.mockClear();

    renderStep("openai_compatible");

    await waitFor(() => expect(getCuratorModels).toHaveBeenCalled());
    for (const [body] of getCuratorModels.mock.calls) {
      expect((body as { api_key?: string }).api_key).toBeUndefined();
    }
  });

  it("does not open Next on a test of values edited while it ran", async () => {
    let answer: (result: { ok: boolean; message: string }) => void = () => {};
    testConnection.mockImplementationOnce(() => new Promise((resolve) => { answer = resolve; }));
    const { update } = renderStep("openai_compatible");
    await userEvent.click(await screen.findByRole("button", { name: /Save & test/i }));
    await waitFor(() => expect(testConnection).toHaveBeenCalled());

    await userEvent.type(screen.getByLabelText(/Server URL/i), "1");
    await act(async () => answer({ ok: true, message: "ok" }));

    expect(update).not.toHaveBeenCalledWith({ curator_ready: true });
  });

  it("keeps what was typed while the saved settings were still loading", async () => {
    let load: (values: Settings) => void = () => {};
    getSettings.mockImplementation(() => new Promise((resolve) => { load = resolve; }));
    const { client } = renderStep("openai_compatible");
    const url = await screen.findByLabelText(/Server URL/i);
    await userEvent.clear(url);
    await userEvent.type(url, "http://typed:1/v1");
    await userEvent.type(screen.getByLabelText(/API key \(optional\)/i), "typed-key");
    await pickCustomModel("typed-model");

    await act(async () =>
      load({
        "curator.provider": "openai_compatible",
        "curator.openai_base_url": "http://saved:2/v1",
        "curator.api_key": "•••••",
        "curator.model": "saved-model",
      } as Settings),
    );
    await waitFor(() => expect(client.getQueryState(queryKeys.settings)?.status).toBe("success"));

    expect(url).toHaveValue("http://typed:1/v1");
    expect(screen.getByLabelText(/API key \(optional\)/i)).toHaveValue("typed-key");
    expect(screen.getByLabelText("Custom model id")).toHaveValue("typed-model");
  });

  it("does not fill in the key or model saved for a different provider", async () => {
    stored({ "curator.provider": "anthropic", "curator.api_key": "•••••", "curator.model": "claude-x" } as Settings);
    const { client } = renderStep("openai_compatible");
    await waitFor(() => expect(client.getQueryState(queryKeys.settings)?.status).toBe("success"));
    await act(async () => {});

    expect(screen.getByLabelText(/API key \(optional\)/i)).toHaveValue("");
    expect(screen.queryByDisplayValue("claude-x")).not.toBeInTheDocument();
  });

  it("stops showing the key as saved once the server address changes", async () => {
    stored({
      "curator.provider": "openai_compatible",
      "curator.api_key": "•••••",
      "curator.openai_base_url": "http://gateway.test",
    } as Settings);
    renderStep("openai_compatible");
    const url = await screen.findByLabelText(/Server URL/i);
    const key = screen.getByLabelText(/API key \(optional\)/i);
    const warning = /server address changed, so enter the API key again/i;
    await waitFor(() => expect(key).toHaveValue("•••••"));
    expect(screen.queryByText(warning)).not.toBeInTheDocument();

    putSettings.mockImplementationOnce((values: Settings) => {
      stored(values);
      return Promise.resolve(values);
    });
    await userEvent.type(url, "/v1");

    expect(key).toHaveValue("");
    expect(screen.getByText(warning)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Save & test/i }));
    await waitFor(() => expect(putSettings).toHaveBeenCalled());
    expect(putSettings.mock.calls[0]?.[0]).toMatchObject({ "curator.api_key": "" });
    await screen.findByText("ok");
    await waitFor(() => expect(screen.queryByText(warning)).not.toBeInTheDocument());
    expect(key).toHaveValue("");
  });

  it("shows what was just saved after Back and Next, not the settings cached before", async () => {
    let saved = {} as Settings;
    getSettings.mockImplementation(() => Promise.resolve(saved));
    putSettings.mockImplementationOnce((values: Settings) => {
      saved = values;
      return Promise.resolve(values);
    });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 60_000 } } });
    const first = renderStep("openai_compatible", client);
    const url = await screen.findByLabelText(/Server URL/i);
    await userEvent.clear(url);
    await userEvent.type(url, "http://gpu-box:8080/v1");
    await userEvent.click(screen.getByRole("button", { name: /Save & test/i }));
    await screen.findByText("ok");
    first.unmount();

    renderStep("openai_compatible", client);

    await waitFor(() => expect(screen.getByLabelText(/Server URL/i)).toHaveValue("http://gpu-box:8080/v1"));
  });

  it.each([
    ["clears", "anthropic", true],
    ["leaves", "openai_compatible", false],
  ])("%s the model for AI agent rows when the saved provider was %s", async (_verb, savedProvider, cleared) => {
    stored({ "curator.provider": savedProvider, "curator.agent_model": "claude-x" } as Settings);
    const { client } = renderStep("openai_compatible");
    await waitFor(() => expect(client.getQueryState(queryKeys.settings)?.status).toBe("success"));

    await userEvent.click(screen.getByRole("button", { name: /Save & test/i }));

    await waitFor(() => expect(putSettings).toHaveBeenCalled());
    expect("curator.agent_model" in putSettings.mock.calls[0]![0]).toBe(cleared);
  });
});

describe("StepCurator — None", () => {
  it("saves it without printing a second copy of what its card says", async () => {
    putSettings.mockClear();
    renderStep("openai_compatible");
    await userEvent.click(await screen.findByRole("button", { name: /^None/ }));
    await waitFor(() => expect(putSettings).toHaveBeenCalledWith({ "curator.provider": "none" }));
    await act(async () => {});
    expect(screen.queryByText(/Built-in picker ready/)).not.toBeInTheDocument();
  });
});
