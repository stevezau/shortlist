import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import { queryKeys } from "@/lib/queries";
import type { Plans, Settings } from "@/lib/types";
import { canLeaveStep, type CuratorProvider } from "@/lib/wizard";
import { StepCurator } from "@/pages/setup/step-curator";
import type { StepProps } from "@/pages/setup/step-props";

const { getSettings, putSettings, testConnection, getCuratorModels, getPlans, startOpenRouter, finishOpenRouter } =
  vi.hoisted(() => ({
    getSettings: vi.fn(() => Promise.resolve({} as Settings)),
    putSettings: vi.fn((v: Settings) => Promise.resolve(v)),
    testConnection: vi.fn((_service: string, _values?: Settings) =>
      Promise.resolve({ ok: true, message: "ok" }),
    ),
    getCuratorModels: vi.fn((_body: unknown) =>
      Promise.resolve({ provider: "openai_compatible", models: [], availability: "available" }),
    ),
    getPlans: vi.fn((): Promise<Plans> => Promise.resolve({ choices: [], plan: null, sign_in: null })),
    startOpenRouter: vi.fn(() => Promise.resolve({ url: "https://openrouter.ai/auth?code_challenge=x" })),
    finishOpenRouter: vi.fn((_code: string) => Promise.resolve({ ok: true, message: "Connected to OpenRouter." })),
  }));

vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof ApiModule>()),
  api: {
    getSettings: () => getSettings(),
    putSettings: (v: Settings) => putSettings(v),
    testConnection: (service: string, values?: Settings) =>
      values ? testConnection(service, values) : testConnection(service),
    getCuratorModels: (body: unknown) => getCuratorModels(body),
    getPlans: () => getPlans(),
    getPlanModels: () => Promise.resolve([]),
    startOpenRouterSignIn: () => startOpenRouter(),
    finishOpenRouterSignIn: (code: string) => finishOpenRouter(code),
  },
}));

const CHOICES = ["ChatGPT", "Claude", "GitHub Copilot"].map((title) => ({
  id: title === "Claude" ? "claude" : title,
  title,
  available: true,
  download_mb: 0,
  pastes_code: true,
  other_way_to: "",
}));
const signedOut: Plans = { choices: CHOICES, plan: null, sign_in: null };
const connected: Plans = {
  ...signedOut,
  plan: { id: "claude", title: "Claude", connected: true, account: "", model: "", in_use: true },
};
const aiPicker = () => within(screen.getByRole("group", { name: "Which AI to connect" }));
const aiChoice = (name: string) => aiPicker().getByRole("radio", { name });
const provider = (name: string) => screen.getByRole("button", { name });
const CARD_OF = { openai_compatible: "server", anthropic: "key", openai: "key", google: "key", none: "none" } as const;
const planPicker = () => screen.findByRole("group", { name: "Which plan do you have?" });

function renderStep(
  provider: CuratorProvider | undefined,
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } }),
  ready = false,
) {
  const update = vi.fn();
  const view = render(
    <QueryClientProvider client={client}>
      <StepCurator
        data={{ curator_provider: provider, curator_ready: ready, ai_choice: provider && CARD_OF[provider] }}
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
    getPlans.mockReset().mockResolvedValue(signedOut);
  });

  it("offers the four choices and none, and asks only what the chosen one needs", async () => {
    const { client } = renderStep("none");

    expect(aiPicker().getAllByRole("radio")).toHaveLength(5);
    for (const name of ["API key", "OpenRouter", "AI plan", "Your own server"]) {
      expect(aiChoice(name)).not.toBeChecked();
    }
    expect(aiChoice("No AI for now")).toBeChecked();
    await waitFor(() => expect(client.getQueryState(queryKeys.plans)?.status).toBe("success"));
    expect(screen.queryByRole("group", { name: "Which plan do you have?" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Continue with OpenRouter" })).not.toBeInTheDocument();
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

  it("starts on API key and saves nothing until something is chosen", async () => {
    putSettings.mockClear();
    const { update, client } = renderStep(undefined);
    await waitFor(() => expect(client.getQueryState(queryKeys.settings)?.status).toBe("success"));
    await act(async () => {});

    expect(aiChoice("API key")).toBeChecked();
    expect(screen.getByLabelText("Claude API key")).toHaveValue("");
    expect(update).not.toHaveBeenCalled();
    expect(putSettings).not.toHaveBeenCalled();
  });

  it("leaves an already-saved provider alone", async () => {
    getSettings.mockResolvedValueOnce({ "curator.provider": "anthropic" } as Settings);
    const { update, client } = renderStep(undefined);
    await screen.findByRole("radio", { name: "No AI for now" });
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

  it("opens Next once the test passes and the key is saved", async () => {
    const { update } = renderStep("openai_compatible");

    await userEvent.click(await screen.findByRole("button", { name: /Save & test/i }));

    await waitFor(() => expect(update).toHaveBeenLastCalledWith(expect.objectContaining({ curator_ready: true })));
    expect(putSettings).toHaveBeenCalled();
  });

  it("saves nothing on a failed test, and Next opens only after Save anyway", async () => {
    stored({ "curator.provider": "openai", "curator.api_key": "•••••" } as Settings);
    testConnection.mockResolvedValueOnce({ ok: false, message: "The server didn’t answer." });
    const { update, client } = renderStep("openai_compatible");
    await waitFor(() => expect(client.getQueryState(queryKeys.settings)?.status).toBe("success"));

    await userEvent.click(screen.getByRole("button", { name: "Save & test" }));

    expect(await screen.findByText("Still using OpenAI.")).toBeInTheDocument();
    expect(screen.getByText("The server didn’t answer.")).toBeInTheDocument();
    expect(putSettings).not.toHaveBeenCalled();
    expect(update).not.toHaveBeenCalled();

    await userEvent.click(screen.getByRole("button", { name: "Save anyway" }));

    await waitFor(() => expect(update).toHaveBeenCalledWith(expect.objectContaining({ curator_ready: true })));
    expect(putSettings).toHaveBeenCalledWith(expect.objectContaining({ "curator.provider": "openai_compatible" }));
    expect(testConnection).toHaveBeenCalledTimes(1);
  });

  it("drops the saved key's mask when another provider is picked", async () => {
    stored({ "curator.provider": "anthropic", "curator.api_key": "•••••" } as Settings);
    renderFlow({ curator_provider: "anthropic" });
    await waitFor(() => expect(screen.getByLabelText("Claude API key")).toHaveValue("•••••"));

    await userEvent.click(provider("OpenAI"));

    expect(screen.queryByLabelText("Claude API key")).toBeNull();
    expect(screen.getByLabelText("OpenAI API key")).toHaveValue("");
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
    await userEvent.click(await screen.findByRole("radio", { name: "No AI for now" }));
    await waitFor(() => expect(putSettings).toHaveBeenCalledWith({ "curator.provider": "none" }));
    await act(async () => {});
    expect(screen.queryByText(/Built-in picker ready/)).not.toBeInTheDocument();
  });
});

/** The step with the wizard's own data, so a choice moves on as it does in setup. */
function renderFlow(initial: StepProps["data"] = {}) {
  let latest = initial;
  function Flow() {
    const [data, setData] = useState(initial);
    latest = data;
    return (
      <StepCurator
        data={data}
        update={(patch) => setData((current) => ({ ...current, ...patch }))}
        next={vi.fn()}
        complete={vi.fn()}
      />
    );
  }
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <Flow />
    </QueryClientProvider>,
  );
  return { nextOpen: () => canLeaveStep(3, latest), data: () => latest };
}

const savedOpenRouter = {
  "curator.provider": "openai_compatible",
  "curator.openai_base_url": "https://openrouter.ai/api/v1",
  "curator.api_key": "•••••",
  "curator.model": "~openai/gpt-luna-latest",
  "curator.agent_model": "some/model",
} as Settings;

describe("StepCurator — connecting", () => {
  beforeEach(() => {
    getSettings.mockReset().mockResolvedValue({} as Settings);
    putSettings.mockClear();
    testConnection.mockClear();
    getPlans.mockReset().mockResolvedValue(signedOut);
    startOpenRouter.mockClear();
    finishOpenRouter.mockReset().mockResolvedValue({ ok: true, message: "Connected to OpenRouter." });
  });

  async function openRouterCode() {
    await userEvent.click(await screen.findByRole("radio", { name: "OpenRouter" }));
    await userEvent.click(await screen.findByRole("button", { name: "Continue with OpenRouter" }));
    return screen.findByRole("textbox", { name: "Paste the code OpenRouter shows you" });
  }

  const planCard = () => aiChoice("AI plan");

  it("holds Next until a plan is signed in, and saves no provider for it", async () => {
    const flow = renderFlow();
    await waitFor(() => expect(getSettings).toHaveBeenCalled());
    putSettings.mockClear();

    await userEvent.click(planCard());

    expect(await planPicker()).toBeInTheDocument();
    expect(flow.nextOpen()).toBe(false);
    expect(putSettings).not.toHaveBeenCalled();
  });

  it("keeps Next closed while a signed-in plan isn't in use", async () => {
    getPlans.mockResolvedValue({ ...connected, plan: { ...connected.plan!, in_use: false } });
    const flow = renderFlow();
    await waitFor(() => expect(getSettings).toHaveBeenCalled());

    await userEvent.click(planCard());

    expect(await screen.findByRole("button", { name: "Use this plan" })).toBeInTheDocument();
    expect(flow.nextOpen()).toBe(false);
  });

  it("drops a half-typed key when the choice changes", async () => {
    renderFlow();
    await userEvent.type(screen.getByLabelText("Claude API key"), "sk-half");

    await userEvent.click(aiChoice("OpenRouter"));
    await userEvent.click(aiChoice("API key"));

    expect(screen.getByLabelText("Claude API key")).toHaveValue("");
  });

  it("opens Next for a connected plan, and closes it again when another card is picked", async () => {
    getPlans.mockResolvedValue(connected);
    const flow = renderFlow();
    await waitFor(() => expect(getSettings).toHaveBeenCalled());

    await userEvent.click(planCard());
    await waitFor(() => expect(flow.nextOpen()).toBe(true));
    expect(await screen.findByRole("button", { name: "Sign out" })).toBeInTheDocument();

    await userEvent.click(aiChoice("API key"));
    await act(async () => {});

    expect(flow.nextOpen()).toBe(false);
  });

  it("signs in with the pasted OpenRouter code and opens Next", async () => {
    const flow = renderFlow();
    const box = await openRouterCode();
    expect(aiChoice("OpenRouter")).toBeChecked();
    expect(screen.getByRole("link", { name: "Open OpenRouter" })).toHaveAttribute("target", "_blank");
    expect(flow.nextOpen()).toBe(false);

    await userEvent.click(box);
    await userEvent.paste(" the-code\n");

    expect(await screen.findByText("Connected to OpenRouter.")).toBeInTheDocument();
    expect(finishOpenRouter).toHaveBeenCalledWith("the-code");
    expect(flow.nextOpen()).toBe(true);
  });

  it("keeps Next closed when the OpenRouter connection doesn't test, after a typed code", async () => {
    finishOpenRouter.mockResolvedValue({ ok: false, message: "OpenRouter has no credit." });
    const flow = renderFlow();
    await userEvent.type(await openRouterCode(), "the-code");
    expect(finishOpenRouter).not.toHaveBeenCalled();

    await userEvent.click(screen.getByRole("button", { name: "Finish sign-in" }));

    expect(await screen.findByText("OpenRouter has no credit.")).toBeInTheDocument();
    expect(flow.nextOpen()).toBe(false);
  });

  it("offers to start again when the sign-in has timed out", async () => {
    finishOpenRouter.mockRejectedValue(new ApiError(422, "The sign-in timed out. Click Start again."));
    renderFlow();
    await userEvent.type(await openRouterCode(), "old");

    await userEvent.click(screen.getByRole("button", { name: "Finish sign-in" }));

    expect(await screen.findByText("The sign-in timed out. Click Start again.")).toBeInTheDocument();
    startOpenRouter.mockClear();
    await userEvent.click(screen.getByRole("button", { name: "Start again" }));
    expect(startOpenRouter).toHaveBeenCalledOnce();
  });

  it("does not open Next for another card when the OpenRouter answer arrives late", async () => {
    let answer: (result: { ok: boolean; message: string }) => void = () => {};
    finishOpenRouter.mockImplementation(() => new Promise((resolve) => { answer = resolve; }));
    const flow = renderFlow();
    await userEvent.type(await openRouterCode(), "the-code");
    await userEvent.click(screen.getByRole("button", { name: "Finish sign-in" }));

    await userEvent.click(aiChoice("API key"));
    await act(async () => answer({ ok: true, message: "ok" }));

    expect(flow.nextOpen()).toBe(false);
  });

  it("saves and tests a key as soon as it is pasted", async () => {
    const flow = renderFlow();
    await userEvent.click(await screen.findByLabelText("Claude API key"));

    await userEvent.paste("sk-pasted ");

    await waitFor(() =>
      expect(putSettings).toHaveBeenCalledWith(
        expect.objectContaining({ "curator.provider": "anthropic", "curator.api_key": "sk-pasted" }),
      ),
    );
    await waitFor(() => expect(flow.nextOpen()).toBe(true));
  });

  it("sends the owner to the chosen company's key page, with the credits note for Claude only", async () => {
    renderFlow();
    expect(await screen.findByRole("link", { name: "Claim them first" })).toHaveAttribute(
      "href",
      "https://claude.ai/settings/billing",
    );
    expect(screen.getByRole("link", { name: "Open Claude’s key page" })).toHaveAttribute(
      "href",
      "https://console.anthropic.com/settings/keys",
    );
    expect(screen.getByText("Choose a model").closest("details")).not.toHaveAttribute("open");

    await userEvent.click(provider("Gemini"));

    expect(screen.queryByRole("link", { name: "Claim them first" })).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open Gemini’s key page" })).toHaveAttribute(
      "href",
      "https://aistudio.google.com/apikey",
    );
  });

  it("starts your own server blank when OpenRouter is what is saved", async () => {
    getSettings.mockResolvedValue(savedOpenRouter);
    renderFlow();
    await waitFor(() => expect(getSettings).toHaveBeenCalled());
    await act(async () => {});

    await userEvent.click(aiChoice("Your own server"));

    expect(screen.getByLabelText("Server URL")).toHaveValue("http://localhost:11434");
    expect(screen.getByLabelText("API key (optional)")).toHaveValue("");
    await userEvent.click(screen.getByRole("button", { name: "Save & test" }));
    await waitFor(() =>
      expect(putSettings).toHaveBeenCalledWith({
        "curator.provider": "openai_compatible",
        "curator.api_key": "",
        "curator.openai_base_url": "http://localhost:11434",
        "curator.model": "",
        "curator.agent_model": "",
      }),
    );
  });
});
