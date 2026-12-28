import { useMutation } from "@tanstack/react-query";
import { Check, Loader2 } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";

import { ModelField } from "@/components/fields/model-field";
import { ChatGptCard } from "@/components/settings/chatgpt-card";
import { TestResult } from "@/components/test-result";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { isSecretUnchanged } from "@/components/ui/secret-input";
import { api } from "@/lib/api";
import { REDACTED } from "@/lib/constants";
import { settingString } from "@/lib/format";
import {
  CURATOR_PROVIDERS,
  type CuratorProviderInfo,
  KEY_LEFT_BEHIND,
  savedKeyLeftBehind,
} from "@/lib/providers";
import { useChatGpt, useCuratorModels, useSaveSettings, useSettings } from "@/lib/queries";
import { useDebouncedValue } from "@/lib/hooks/use-debounced-value";
import { cn } from "@/lib/utils";

import type { StepProps } from "./step-props";

/**
 * Step 3 — five provider cards. Keys are BYO, stored
 * encrypted at rest server-side, and redacted in the UI after save. "None"
 * is a proudly first-class choice, not a degraded mode.
 */
export function StepCurator({ data, update }: StepProps) {
  const selected = CURATOR_PROVIDERS.find(
    (p) => p.id === data.curator_provider,
  );
  const [apiKey, setApiKey] = useState("");
  const [ollamaUrl, setOllamaUrl] = useState("http://localhost:11434");
  const [urlTyped, setUrlTyped] = useState(false);
  const [model, setModel] = useState(selected?.defaultModel ?? "");
  const keyId = useId();
  const modelId = useId();
  const ollamaId = useId();

  // Coming back to this step (Back/Next) remounts it — seed the fields from what's already saved so
  // the key (redacted "•••••"), model, and Ollama URL survive the round trip. Only overrides the
  // defaults above when a value is actually on file; a re-sent "•••••" is a no-op on the backend.
  // A field the owner has already typed in is left alone, however late the settings arrive.
  const settings = useSettings();
  const chatgpt = useChatGpt();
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
    mutationFn: async (provider: CuratorProviderInfo) => {
      await saveSettings.mutateAsync({
        "curator.provider": provider.id,
        // Saved whenever the field is on screen, required or not: a blank optional key is the owner
        // saying "this server wants none", which the curator turns into its placeholder.
        ...(provider.needsKey || provider.optionalKey
          ? { "curator.api_key": shownKey }
          : {}),
        // Each URL-taking provider stores its endpoint under its own setting key.
        ...(provider.needsUrl && provider.urlKey
          ? { [provider.urlKey]: ollamaUrl }
          : {}),
        // Blank is saved too: it means the sensible default, and clears another provider's model.
        ...(provider.id !== "none" ? { "curator.model": model } : {}),
        // The wizard has no field for this one, and a model name belongs to one provider. None keeps it, as it
        // keeps the main model: the next provider picked clears it.
        ...(provider.id !== "none" && provider.id !== settingString(settings.data ?? {}, "curator.provider")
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
    onSuccess: (result, provider, testedRevision) => {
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
    });
    setModel(provider.defaultModel);
    saveAndTest.reset();
    if (provider.id === "none") saveAndTest.mutate(provider);
  };

  // Nothing chosen yet, and nothing but the default saved: start on "None", so Next is open and the
  // honest answer to "do I need this?" is already selected. An owner with a provider already on
  // file is not touched, since picking None for them would save over it.
  const preselected = useRef(false);
  const savedProvider = settings.data
    ? settingString(settings.data, "curator.provider")
    : undefined;
  /* eslint-disable react-hooks/set-state-in-effect */
  useEffect(() => {
    if (preselected.current || data.curator_provider) return;
    if (savedProvider === undefined || (savedProvider !== "" && savedProvider !== "none")) return;
    preselected.current = true;
    const none = CURATOR_PROVIDERS.find((p) => p.id === "none");
    if (none) choose(none);
    // `choose` is recreated every render; this runs once, guarded by `preselected`.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [savedProvider, data.curator_provider]);
  /* eslint-enable react-hooks/set-state-in-effect */

  return (
    <div className="space-y-6">
      <div className="grid gap-3 sm:grid-cols-2">
        {[...CURATOR_PROVIDERS].sort((a, b) => Number(b.id === "none") - Number(a.id === "none")).map((provider) => (
          <button
            key={provider.id}
            type="button"
            onClick={() => choose(provider)}
            aria-pressed={data.curator_provider === provider.id}
            className={cn(
              "rounded-lg text-left",
              data.curator_provider === provider.id && "ring-2 ring-primary",
            )}
          >
            <Card className="h-full">
              <CardHeader className="p-4">
                <CardTitle className="flex items-center justify-between text-base">
                  {provider.label}
                  {data.curator_provider === provider.id && (
                    <Check
                      className="h-4 w-4 text-primary"
                      aria-hidden="true"
                    />
                  )}
                </CardTitle>
                <CardDescription>{provider.cost}</CardDescription>
              </CardHeader>
            </Card>
          </button>
        ))}
      </div>

      {selected?.id === "none" && chatgpt.data && chatgpt.data.status !== "connected" && (
        <p className="text-sm text-muted-foreground">
          With no AI connected, Ask Shortlist can’t answer and you can’t describe a row for the AI to fill.
        </p>
      )}

      {selected && selected.id !== "none" && (
        <Card>
          <CardContent className="space-y-4 pt-6">
            {/* URL before key: for the one provider that takes both, the address IS the choice and
                the key only qualifies it — a local server never needs one. */}
            {selected.needsUrl && (
              <div className="space-y-2">
                <Label htmlFor={ollamaId}>
                  {selected.urlLabel ?? "Server URL"}
                </Label>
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
            )}
            {(selected.needsKey || selected.optionalKey) && (
              <div className="space-y-2">
                <Label htmlFor={keyId}>
                  {selected.needsKey
                    ? `${selected.label} API key`
                    : "API key (optional)"}
                </Label>
                <Input
                  id={keyId}
                  type="password"
                  value={shownKey}
                  onChange={(event) => edit("apiKey", setApiKey)(event.target.value)}
                  autoComplete="off"
                />
                {addressMoved && isSecretUnchanged(shownKey) && (
                  <p className="text-sm text-warning">{KEY_LEFT_BEHIND}</p>
                )}
                {selected.keyHint && (
                  <p className="text-sm text-muted-foreground">
                    {selected.keyHint}
                  </p>
                )}
                <p className="text-sm text-muted-foreground">Keys are stored encrypted.</p>
                {selected.keyUrl && (
                  <p className="text-sm text-muted-foreground">
                    Get a key at{" "}
                    <a
                      href={selected.keyUrl}
                      target="_blank"
                      rel="noreferrer"
                      className="text-primary underline-offset-4 hover:underline"
                    >
                      {new URL(selected.keyUrl).host}
                    </a>
                    .
                  </p>
                )}
              </div>
            )}
            <div className="space-y-2">
              <Label htmlFor={modelId}>Model</Label>
              <ModelField
                // Remount on provider switch so a left-open "Custom…" box resets to the dropdown.
                key={selected.id}
                id={modelId}
                value={model}
                placeholder={selected.defaultModel}
                models={modelOptions}
                loading={models.isFetching}
                // A refused key fails both; the test below says which key and what to do.
                error={!testFailed && (models.isError || models.data?.availability === "unavailable")}
                onChange={edit("model", setModel)}
              />
            </div>
            <Button
              onClick={() => saveAndTest.mutate(selected)}
              disabled={
                saveAndTest.isPending ||
                (selected.needsKey && apiKey.trim().length === 0)
              }
            >
              {saveAndTest.isPending && (
                <Loader2 className="animate-spin" aria-hidden="true" />
              )}
              Save & test
            </Button>
          </CardContent>
        </Card>
      )}

      {/* "None" has nothing to test: its card already says what it does. */}
      {saveAndTest.isSuccess && saveAndTest.variables.id !== "none" && <TestResult result={saveAndTest.data} />}
      {saveAndTest.isError && (
        <TestResult
          error={saveAndTest.error}
          errorFallback="Couldn’t test the provider. Check the key, then try again."
        />
      )}

      {/* Beside whichever provider is picked: the plan is a second connection, not a provider. */}
      <Card>
        <ChatGptCard />
      </Card>
    </div>
  );
}
