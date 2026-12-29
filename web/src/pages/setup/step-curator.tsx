import { useMutation } from "@tanstack/react-query";
import { ExternalLink, Loader2 } from "lucide-react";
import { useEffect, useId, useRef, useState, type ClipboardEvent } from "react";

import { ChoiceCard } from "@/components/ai/choice-card";
import { OpenRouterSignIn } from "@/components/ai/openrouter-sign-in";
import { PlanPanel } from "@/components/ai/plan-panel";
import { ModelField } from "@/components/fields/model-field";
import { Segmented } from "@/components/fields/segmented";
import { TestResult } from "@/components/test-result";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { isSecretUnchanged } from "@/components/ui/secret-input";
import { api } from "@/lib/api";
import { REDACTED } from "@/lib/constants";
import { settingString } from "@/lib/format";
import {
  AI_CHOICES,
  aiKind,
  type AiKind,
  CURATOR_PROVIDERS,
  type CuratorProviderInfo,
  KEY_LEFT_BEHIND,
  savedKeyLeftBehind,
} from "@/lib/providers";
import { useCuratorModels, usePlans, useSaveSettings, useSettings } from "@/lib/queries";
import { useDebouncedValue } from "@/lib/hooks/use-debounced-value";

import type { Settings } from "@/lib/types";

import type { StepProps } from "./step-props";

const DEFAULT_SERVER_URL = "http://localhost:11434";
const CREDITS_URL = "https://claude.ai/settings/billing";
const KEY_PROVIDERS = CURATOR_PROVIDERS.filter((p) => p.needsKey);
const GROUP_HEADING = "text-sm font-medium text-muted-foreground";

/** The card that offers `provider`. OpenRouter shares its id with a server of one's own; the saved address says which. */
function cardOf(provider: string | undefined, saved: Settings): AiKind | undefined {
  if (provider === undefined || provider === "none") return provider;
  if (provider !== "openai_compatible") return "key";
  return aiKind(saved) === "openrouter" ? "openrouter" : "server";
}

/**
 * Step 3: connect an AI, or none. Keys are BYO, stored encrypted at rest server-side, and redacted in the UI
 * after save. "No AI" is a proudly first-class choice, not a degraded mode.
 */
export function StepCurator({ data, update }: StepProps) {
  const selected = CURATOR_PROVIDERS.find(
    (p) => p.id === data.curator_provider,
  );
  const [apiKey, setApiKey] = useState("");
  const [ollamaUrl, setOllamaUrl] = useState(DEFAULT_SERVER_URL);
  const [urlTyped, setUrlTyped] = useState(false);
  const [model, setModel] = useState(selected?.defaultModel ?? "");
  const keyId = useId();
  const modelId = useId();
  const ollamaId = useId();
  const pasteHintId = useId();

  // Coming back to this step (Back/Next) remounts it — seed the fields from what's already saved so
  // the key (redacted "•••••"), model, and Ollama URL survive the round trip. Only overrides the
  // defaults above when a value is actually on file; a re-sent "•••••" is a no-op on the backend.
  // A field the owner has already typed in is left alone, however late the settings arrive.
  const settings = useSettings();
  const plans = usePlans();
  const seeded = useRef(false);
  const edited = useRef({ apiKey: false, url: false, model: false });
  useEffect(() => {
    const saved = settings.data;
    // Not while a cached copy is being read again: it may predate the last save.
    if (seeded.current || !saved || settings.isFetching) return;
    seeded.current = true;
    // The saved key and model belong to the saved provider; offering them to another one would
    // save them against it.
    const savedFor = settingString(saved, "curator.provider");
    // OpenRouter's address, key and model belong to its own card, not to a server or a typed key.
    if (aiKind(saved) === "openrouter") return;
    const sameProvider = !data.curator_provider || data.curator_provider === savedFor;
    const savedKey = settingString(saved, "curator.api_key");
    if (savedKey && sameProvider && !edited.current.apiKey) setApiKey(savedKey);
    const savedUrl = settingString(saved, "curator.openai_base_url");
    if (savedUrl && !edited.current.url) setOllamaUrl(savedUrl);
    const savedModel = settingString(saved, "curator.model");
    if (savedModel && sameProvider && !edited.current.model) setModel(savedModel);
  }, [settings.data, settings.isFetching, data.curator_provider]);

  // List the selected provider's models from the key/URL being entered right now. The whole
  // (provider, key, url) generation is debounced together, and the fetch fires only once the form
  // settles — so switching provider never pairs the old key with the new provider, and typing a key
  // doesn't refetch per keystroke. An empty list (no key yet, or a provider that can't list) just
  // leaves the dropdown with its "Sensible default" and "Custom…" options.
  const providerId = selected?.id ?? "none";
  // The saved key stays with the address it was saved for, so its dots must not stand beside another.
  const addressMoved = urlTyped && savedKeyLeftBehind(settings.data ?? {}, providerId, ollamaUrl);
  const shownKey = addressMoved && apiKey === REDACTED ? "" : apiKey;
  const formGeneration = `${providerId} ${shownKey} ${ollamaUrl}`;
  const settled = useDebouncedValue(formGeneration, 500) === formGeneration;
  const credential = selected?.needsUrl ? ollamaUrl : shownKey;
  const models = useCuratorModels(
    { provider: providerId, apiKey: shownKey, ollamaUrl },
    Boolean(selected && selected.id !== "none" && credential) && settled,
  );
  const modelOptions = models.data?.models ?? [];

  const saveSettings = useSaveSettings();
  // Counts edits and provider switches, so a test that answers late can't vouch for values that
  // are no longer on screen.
  const revision = useRef(0);
  const saveAndTest = useMutation({
    onMutate: () => revision.current,
    mutationFn: async ({ provider, pastedKey }: { provider: CuratorProviderInfo; pastedKey?: string }) => {
      await saveSettings.mutateAsync({
        "curator.provider": provider.id,
        // Saved whenever the field is on screen, required or not: a blank optional key is the owner
        // saying "this server wants none", which the curator turns into its placeholder.
        ...(provider.needsKey || provider.optionalKey
          ? { "curator.api_key": pastedKey ?? shownKey }
          : {}),
        // Each URL-taking provider stores its endpoint under its own setting key.
        ...(provider.needsUrl && provider.urlKey
          ? { [provider.urlKey]: ollamaUrl }
          : {}),
        // Blank is saved too: it means the sensible default, and clears another provider's model.
        ...(provider.id !== "none" ? { "curator.model": model } : {}),
        // The wizard has no field for this one, and a model name belongs to one provider. None keeps it, as it
        // keeps the main model: the next provider picked clears it. OpenRouter saves under the same id as a
        // server of one's own.
        ...(provider.id !== "none" &&
        (provider.id !== settingString(settings.data ?? {}, "curator.provider") ||
          aiKind(settings.data ?? {}) === "openrouter")
          ? { "curator.agent_model": "" }
          : {}),
      });
      // The save removed the key its dots stood for.
      if (addressMoved) setApiKey((key) => (key === REDACTED ? "" : key));
      if (provider.id === "none")
        return {
          ok: true,
          message: "Built-in picker ready. No AI provider needed.",
        };
      return api.testConnection("llm");
    },
    onSuccess: (result, { provider }, testedRevision) => {
      // Only a passing test opens the Next gate. testConnection resolves even when the key is
      // wrong (ok: false) — so gate on result.ok, not merely on the call succeeding.
      if (provider.id !== "none" && testedRevision === revision.current) {
        update({ curator_ready: result.ok === true });
      }
    },
  });

  const testFailed = saveAndTest.isError || saveAndTest.data?.ok === false;

  // Anything typed after a passing test is neither saved nor tested: close Next until it is.
  const edit = (field: keyof typeof edited.current, setValue: (value: string) => void) => (value: string) => {
    edited.current[field] = true;
    revision.current += 1;
    setValue(value);
    if (data.curator_ready) update({ curator_ready: false });
    saveAndTest.reset();
  };

  // Which card is checked. None is, until the owner or the preselection below picks one.
  const choice = data.ai_choice ?? cardOf(data.curator_provider, settings.data ?? {});
  // A sign-in that answers after another card was picked must not open Next for that one.
  const choiceRef = useRef(choice);
  useEffect(() => {
    choiceRef.current = choice;
  });

  const choose = (provider: CuratorProviderInfo) => {
    revision.current += 1;
    // Switching to a different provider must drop any seeded "•••••": that mask belongs to the
    // previously-saved provider's key, and leaving it would imply this provider already has one
    // (and re-save it against the wrong key).
    if (provider.id !== data.curator_provider) setApiKey("");
    // "none" is ready immediately; a key/URL provider isn't ready until Save & test passes, so the
    // gate closes on selection and only reopens on a successful test.
    update({
      curator_provider: provider.id,
      curator_ready: provider.id === "none",
      ai_choice: provider.id === "openai_compatible" ? "server" : undefined,
    });
    setModel(provider.defaultModel);
    saveAndTest.reset();
    if (provider.id === "none") saveAndTest.mutate({ provider });
  };

  const chooseKey = () =>
    choose(
      KEY_PROVIDERS.find((p) => p.id === data.curator_provider) ??
        KEY_PROVIDERS.find((p) => p.id === savedProvider) ??
        KEY_PROVIDERS[0]!,
    );

  const chooseServer = () => {
    const server = CURATOR_PROVIDERS.find((p) => p.id === "openai_compatible")!;
    choose(server);
    // What this form holds may be OpenRouter's, which shares the provider id.
    if (aiKind(settings.data ?? {}) === "openrouter") {
      setOllamaUrl(DEFAULT_SERVER_URL);
      setUrlTyped(false);
      setApiKey("");
    }
  };

  // A sign-in saves nothing until it finishes, so choosing one only closes Next.
  const chooseSignIn = (signIn: "plan" | "openrouter") => {
    if (choice === signIn) return;
    revision.current += 1;
    saveAndTest.reset();
    update({ ai_choice: signIn, curator_ready: false });
  };

  const planConnected = plans.data?.plan?.connected === true;
  useEffect(() => {
    if (choice !== "plan" || plans.data === undefined) return;
    if (planConnected !== Boolean(data.curator_ready)) update({ curator_ready: planConnected });
  }, [choice, plans.data, planConnected, data.curator_ready, update]);

  // Nothing chosen yet, and nothing but the default saved: start on "No AI", so Next is open and the
  // honest answer to "do I need this?" is already selected. An owner with a provider already on
  // file is not touched, since picking None for them would save over it.
  const preselected = useRef(false);
  const savedProvider = settings.data
    ? settingString(settings.data, "curator.provider")
    : undefined;
  /* eslint-disable react-hooks/set-state-in-effect */
  useEffect(() => {
    if (preselected.current || data.curator_provider || data.ai_choice) return;
    if (savedProvider === undefined || (savedProvider !== "" && savedProvider !== "none")) return;
    preselected.current = true;
    const none = CURATOR_PROVIDERS.find((p) => p.id === "none");
    if (none) choose(none);
    // `choose` is recreated every render; this runs once, guarded by `preselected`.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [savedProvider, data.curator_provider, data.ai_choice]);
  /* eslint-enable react-hooks/set-state-in-effect */

  // A pasted key is the whole of it, so it is saved and tested without another press.
  const pasteKey = (provider: CuratorProviderInfo) => (event: ClipboardEvent) => {
    const pasted = event.clipboardData.getData("text").trim();
    if (!pasted || saveAndTest.isPending) return;
    event.preventDefault();
    edit("apiKey", setApiKey)(pasted);
    saveAndTest.mutate({ provider, pastedKey: pasted });
  };

  const keyWarning = addressMoved && isSecretUnchanged(shownKey) && (
    <p className="text-sm text-warning">{KEY_LEFT_BEHIND}</p>
  );

  const modelField = (provider: CuratorProviderInfo) => (
    <div className="space-y-2">
      <Label htmlFor={modelId}>Model</Label>
      <ModelField
        // Remount on provider switch so a left-open "Custom…" box resets to the dropdown.
        key={provider.id}
        id={modelId}
        value={model}
        placeholder={provider.defaultModel}
        models={modelOptions}
        loading={models.isFetching}
        // A refused key fails both; the test below says which key and what to do.
        error={!testFailed && (models.isError || models.data?.availability === "unavailable")}
        onChange={edit("model", setModel)}
      />
    </div>
  );

  const saveButton = (provider: CuratorProviderInfo) => (
    <Button
      onClick={() => saveAndTest.mutate({ provider })}
      disabled={saveAndTest.isPending || (provider.needsKey && apiKey.trim().length === 0)}
    >
      {saveAndTest.isPending && <Loader2 className="animate-spin" aria-hidden="true" />}
      Save & test
    </Button>
  );

  const testLine = (
    <>
      {saveAndTest.isSuccess && saveAndTest.variables.provider.id !== "none" && (
        <TestResult result={saveAndTest.data} />
      )}
      {saveAndTest.isError && (
        <TestResult
          error={saveAndTest.error}
          errorFallback="Couldn’t test the provider. Check the key, then try again."
        />
      )}
    </>
  );

  // The sign-in cards offer their button until another choice is made.
  const unchosen = choice === undefined || choice === "none";

  return (
    <fieldset className="space-y-3">
      <legend className="sr-only">Which AI to connect</legend>
      <p className={GROUP_HEADING}>Sign in with your account</p>
      <ChoiceCard
        title={AI_CHOICES.plan.title}
        description={AI_CHOICES.plan.setup}
        tag={<Badge variant="accent">No API key</Badge>}
        checked={choice === "plan"}
        onChoose={() => chooseSignIn("plan")}
      >
        {(choice === "plan" || (unchosen && !planConnected)) && (
          <PlanPanel onBegin={() => chooseSignIn("plan")} />
        )}
      </ChoiceCard>
      <ChoiceCard
        title={AI_CHOICES.openrouter.title}
        description={AI_CHOICES.openrouter.setup}
        checked={choice === "openrouter"}
        onChoose={() => chooseSignIn("openrouter")}
      >
        {(choice === "openrouter" || unchosen) && (
          <OpenRouterSignIn
            onBegin={() => chooseSignIn("openrouter")}
            connected={choice === "openrouter" && data.curator_ready === true}
            onFinished={(result) => {
              if (choiceRef.current !== "openrouter") return;
              update({ curator_provider: "openai_compatible", curator_ready: result.ok });
            }}
          />
        )}
      </ChoiceCard>

      <p className={`pt-2 ${GROUP_HEADING}`}>Or set it up yourself</p>
      <ChoiceCard
        title={AI_CHOICES.key.title}
        description={AI_CHOICES.key.setup}
        checked={choice === "key"}
        onChoose={chooseKey}
      >
        {choice === "key" && selected?.needsKey && (
          <>
            <Segmented
              ariaLabel="AI provider"
              value={selected.id}
              options={KEY_PROVIDERS.map((p) => ({ value: p.id, label: p.label }))}
              onChange={(id) => {
                if (id !== selected.id) choose(KEY_PROVIDERS.find((p) => p.id === id)!);
              }}
            />
            {selected.id === "anthropic" && (
              <p className="rounded-lg border border-primary/40 bg-primary/10 p-3 text-sm">
                On Claude Max, Ultra or Team? Your plan includes API credits every month.{" "}
                <a
                  href={CREDITS_URL}
                  target="_blank"
                  rel="noreferrer"
                  className="underline underline-offset-2"
                >
                  Claim them first
                </a>
              </p>
            )}
            <p className="text-sm">1. Make a key on {selected.label}’s site.</p>
            <Button asChild variant="outline" size="sm">
              <a href={selected.keyUrl} target="_blank" rel="noreferrer">
                Open {selected.label}’s key page
                <ExternalLink aria-hidden="true" />
              </a>
            </Button>
            <p id={pasteHintId} className="text-sm">
              2. Paste it here. It is tested straight away and stored encrypted.
            </p>
            <Input
              id={keyId}
              type="password"
              aria-label={`${selected.label} API key`}
              aria-describedby={pasteHintId}
              value={shownKey}
              onPaste={pasteKey(selected)}
              onChange={(event) => edit("apiKey", setApiKey)(event.target.value)}
              autoComplete="off"
            />
            <details className="text-sm">
              <summary className="cursor-pointer text-muted-foreground hover:text-foreground">Choose a model</summary>
              <div className="mt-3">{modelField(selected)}</div>
            </details>
            {saveButton(selected)}
            {testLine}
          </>
        )}
      </ChoiceCard>
      <ChoiceCard
        title={AI_CHOICES.server.title}
        description={AI_CHOICES.server.setup}
        checked={choice === "server"}
        onChoose={chooseServer}
      >
        {choice === "server" && selected?.needsUrl && (
          <>
            {/* URL before key: the address IS the choice, and a local server never needs a key. */}
            <div className="space-y-2">
              <Label htmlFor={ollamaId}>{selected.urlLabel ?? "Server URL"}</Label>
              <Input
                id={ollamaId}
                value={ollamaUrl}
                onChange={(event) => {
                  setUrlTyped(true);
                  edit("url", setOllamaUrl)(event.target.value);
                }}
                placeholder={selected.urlPlaceholder}
                autoComplete="off"
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor={keyId}>API key (optional)</Label>
              <Input
                id={keyId}
                type="password"
                value={shownKey}
                onChange={(event) => edit("apiKey", setApiKey)(event.target.value)}
                autoComplete="off"
              />
              {keyWarning}
              <p className="text-sm text-muted-foreground">{selected.keyHint}</p>
            </div>
            {modelField(selected)}
            {saveButton(selected)}
            {testLine}
          </>
        )}
      </ChoiceCard>
      <ChoiceCard
        title={AI_CHOICES.none.title}
        description={AI_CHOICES.none.setup}
        checked={choice === "none"}
        onChoose={() => choose(CURATOR_PROVIDERS.find((p) => p.id === "none")!)}
      />
    </fieldset>
  );
}
