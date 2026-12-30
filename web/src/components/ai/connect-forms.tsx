import { useMutation } from "@tanstack/react-query";
import { ExternalLink, Loader2 } from "lucide-react";
import { useEffect, useId, useRef, useState, type ClipboardEvent, type ReactNode } from "react";

import { ModelField } from "@/components/fields/model-field";
import { Segmented } from "@/components/fields/segmented";
import { TestResult } from "@/components/test-result";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { isSecretUnchanged } from "@/components/ui/secret-input";
import { api } from "@/lib/api";
import { REDACTED } from "@/lib/constants";
import { settingString } from "@/lib/format";
import { useDebouncedValue } from "@/lib/hooks/use-debounced-value";
import {
  aiKind,
  CURATOR_PROVIDERS,
  type CuratorProviderInfo,
  findProvider,
  KEY_LEFT_BEHIND,
  savedKeyLeftBehind,
} from "@/lib/providers";
import { useCuratorModels, useSaveSettings } from "@/lib/queries";
import type { ConnectionTestResult, Settings } from "@/lib/types";

const DEFAULT_SERVER_URL = "http://localhost:11434";
const CREDITS_URL = "https://claude.ai/settings/billing";
const KEY_PROVIDERS = CURATOR_PROVIDERS.filter((p) => p.needsKey);

export interface FormProps {
  settings: Settings;
  /** The name of the AI in use, for what a failed test leaves running. "" with none. */
  inUseName: string;
  /** Said beside the button before this takes another AI's place. */
  replaces?: string;
  /** The values are saved; `result` is how they tested. */
  onSaved: (result: ConnectionTestResult, saved: Settings) => void;
  /** Something was typed or picked, so an earlier result is about something else. */
  onEdit?: () => void;
}

/**
 * Test first, save when it answers, so a new AI never takes the place of a working one until it has. A saved key
 * can't be sent for a test, so where the box still holds its dots the save comes first.
 */
function useTryAndSave({ onSaved, onEdit }: FormProps) {
  const save = useSaveSettings();
  // Counts edits, so a test that answers late neither saves nor vouches for values no longer on screen.
  const revision = useRef(0);
  useEffect(() => () => void (revision.current += 1), []);

  const attempt = useMutation({
    mutationFn: async (values: Settings) => {
      const at = revision.current;
      const unsaved = values["curator.api_key"] !== REDACTED;
      let result: ConnectionTestResult | undefined;
      if (unsaved) {
        result = await api.testConnection("llm", values);
        if (at !== revision.current) return null;
        if (!result.ok) return { result, saved: false };
      }
      await save.mutateAsync(values);
      const tested = result ?? (await api.testConnection("llm"));
      // Here and not in `onSuccess`, which an edit made while it saved would cancel.
      onSaved(tested, values);
      return { result: tested, saved: true };
    },
  });
  const anyway = useMutation({
    mutationFn: async ({ values, result }: { values: Settings; result: ConnectionTestResult }) => {
      await save.mutateAsync(values);
      onSaved(result, values);
    },
  });

  const edited = () => {
    revision.current += 1;
    attempt.reset();
    anyway.reset();
    onEdit?.();
  };
  return { attempt, anyway, edited };
}

function Outcome({ form, inUseName }: { form: ReturnType<typeof useTryAndSave>; inUseName: string }) {
  const { attempt, anyway } = form;
  const refused = attempt.data?.saved === false;
  return (
    <>
      {attempt.isPending && (
        <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 aria-hidden="true" className="size-4 animate-spin motion-reduce:animate-none" />
          Checking it works
        </p>
      )}
      {attempt.data && <TestResult result={attempt.data.result} />}
      {attempt.isError && (
        <TestResult error={attempt.error} errorFallback="Couldn’t test the provider. Check the key, then try again." />
      )}
      {refused && (
        <div className="flex flex-wrap items-center gap-3 text-sm">
          {inUseName && <span>Still using {inUseName}.</span>}
          <Button
            type="button"
            variant="outline"
            size="sm"
            loading={anyway.isPending}
            onClick={() => anyway.mutate({ values: attempt.variables!, result: attempt.data!.result })}
          >
            Save anyway
          </Button>
        </div>
      )}
      {anyway.isError && <TestResult error={anyway.error} errorFallback="Couldn’t save that. Try again." />}
    </>
  );
}

function SaveButton({ replaces, disabled, onClick }: { replaces?: string; disabled: boolean; onClick: () => void }) {
  return (
    <div className="flex flex-wrap items-center gap-3">
      {replaces && <span className="text-sm text-muted-foreground">{replaces}</span>}
      <Button type="button" onClick={onClick} disabled={disabled}>
        Save & test
      </Button>
    </div>
  );
}

/** The models the key or server being entered offers, asked for once the form settles. */
function useModels(provider: string, apiKey: string, url: string, enabled: boolean) {
  const generation = `${provider} ${apiKey} ${url}`;
  const settled = useDebouncedValue(generation, 500) === generation;
  return useCuratorModels({ provider, apiKey, ollamaUrl: url }, enabled && settled);
}

/** A key from Claude, OpenAI or Gemini. */
export function KeyForm(props: FormProps) {
  const saved = settingString(props.settings, "curator.provider");
  const [picked, setPicked] = useState<string>();
  const provider =
    findProvider(picked ?? "") ?? KEY_PROVIDERS.find((p) => p.id === saved) ?? KEY_PROVIDERS[0]!;
  return (
    <div className="space-y-3">
      <Segmented
        ariaLabel="AI provider"
        value={provider.id}
        options={KEY_PROVIDERS.map((p) => ({ value: p.id, label: p.label }))}
        onChange={(id) => {
          if (id === provider.id) return;
          setPicked(id);
          props.onEdit?.();
        }}
      />
      <p className="text-sm text-muted-foreground">{provider.line}</p>
      {/* Remounted for each provider, so no typed key or result crosses. */}
      <KeyFields key={provider.id} provider={provider} {...props} />
    </div>
  );
}

function KeyFields({ provider, ...props }: FormProps & { provider: CuratorProviderInfo }) {
  const { settings, inUseName } = props;
  const keyId = useId();
  const modelId = useId();
  const hintId = useId();
  // The saved key and model belong to the saved provider.
  const same = settingString(settings, "curator.provider") === provider.id;
  // One key takes another's place too.
  const replaces = props.replaces ?? (inUseName && !same ? `This replaces ${inUseName}.` : undefined);
  const [typedKey, setKey] = useState<string>();
  const [typedModel, setModel] = useState<string>();
  const key = typedKey ?? (same ? settingString(settings, "curator.api_key") : "");
  const model = typedModel ?? ((same && settingString(settings, "curator.model")) || provider.defaultModel);
  const form = useTryAndSave(props);
  const models = useModels(provider.id, key, "", Boolean(key));

  const values = (apiKey: string): Settings => ({
    "curator.provider": provider.id,
    "curator.api_key": apiKey,
    "curator.model": model,
    // A model name belongs to one provider.
    ...(!same && { "curator.agent_model": "" }),
  });
  // A pasted key is the whole of it, so it is tested and saved without another press.
  const paste = (event: ClipboardEvent) => {
    const pasted = event.clipboardData.getData("text").trim();
    if (!pasted || form.attempt.isPending) return;
    event.preventDefault();
    form.edited();
    setKey(pasted);
    form.attempt.mutate(values(pasted));
  };
  const refused = form.attempt.data?.saved === false || form.attempt.isError;

  return (
    <div className="space-y-3">
      {provider.id === "anthropic" && (
        <p className="rounded-lg border border-primary/40 bg-primary/10 p-3 text-sm">
          On Claude Max, Ultra or Team? Your plan includes API credits every month.{" "}
          <a href={CREDITS_URL} target="_blank" rel="noreferrer" className="underline underline-offset-2">
            Claim them first
          </a>
        </p>
      )}
      <p className="text-sm">1. Make a key on {provider.label}’s site.</p>
      <Button asChild variant="outline" size="sm">
        <a href={provider.keyUrl} target="_blank" rel="noreferrer">
          Open {provider.label}’s key page
          <ExternalLink aria-hidden="true" />
        </a>
      </Button>
      <p id={hintId} className="text-sm">
        2. Paste it here. It is tested straight away and stored encrypted.
      </p>
      <Input
        id={keyId}
        type="password"
        aria-label={`${provider.label} API key`}
        aria-describedby={hintId}
        value={key}
        onPaste={paste}
        onChange={(event) => {
          form.edited();
          setKey(event.target.value);
        }}
        autoComplete="off"
      />
      <details className="text-sm">
        <summary className="cursor-pointer text-muted-foreground hover:text-foreground">Choose a model</summary>
        <div className="mt-3">
          <ModelChoice
            id={modelId}
            placeholder={provider.defaultModel}
            value={model}
            models={models}
            // A refused key fails both; the result below says which key and what to do.
            quiet={refused}
            onChange={(value) => {
              form.edited();
              setModel(value);
            }}
          />
        </div>
      </details>
      <SaveButton
        replaces={replaces}
        disabled={form.attempt.isPending || !key.trim()}
        onClick={() => form.attempt.mutate(values(key))}
      />
      <Outcome form={form} inUseName={inUseName} />
    </div>
  );
}

/** A model server the owner runs. */
export function ServerForm(props: FormProps) {
  const { settings, inUseName, replaces } = props;
  const provider = findProvider("openai_compatible")!;
  const urlId = useId();
  const keyId = useId();
  const modelId = useId();
  // OpenRouter saves under the same provider id, and none of what it saved belongs here.
  const same = aiKind(settings) === "server";
  const [typedUrl, setUrl] = useState<string>();
  const [typedKey, setKey] = useState<string>();
  const [typedModel, setModel] = useState<string>();
  const url = typedUrl ?? ((same && settingString(settings, "curator.openai_base_url")) || DEFAULT_SERVER_URL);
  // The saved key stays with the address it was saved for, so its dots must not stand beside another.
  const moved = same && typedUrl !== undefined && savedKeyLeftBehind(settings, provider.id, url);
  const savedKey = same && !moved ? settingString(settings, "curator.api_key") : "";
  const key = typedKey === undefined || (moved && typedKey === REDACTED) ? savedKey : typedKey;
  const model = typedModel ?? (same ? settingString(settings, "curator.model") : "");
  const form = useTryAndSave(props);
  // With no key in the box the server uses the saved one, which must not reach another address.
  const otherAddress =
    !same &&
    settingString(settings, "curator.provider") === provider.id &&
    settingString(settings, "curator.api_key") === REDACTED;
  const models = useModels(provider.id, key, url, Boolean(url) && !(otherAddress && !key));
  const values = (): Settings => ({
    "curator.provider": provider.id,
    "curator.api_key": key,
    "curator.openai_base_url": url,
    "curator.model": model,
    ...(!same && { "curator.agent_model": "" }),
  });
  const edit = (set: (value: string) => void) => (value: string) => {
    form.edited();
    set(value);
  };

  return (
    <div className="space-y-3">
      {/* URL before key: the address IS the choice, and a local server never needs a key. */}
      <div className="space-y-2">
        <Label htmlFor={urlId}>{provider.urlLabel}</Label>
        <Input
          id={urlId}
          value={url}
          onChange={(event) => edit(setUrl)(event.target.value)}
          placeholder={provider.urlPlaceholder}
          autoComplete="off"
        />
      </div>
      <div className="space-y-2">
        <Label htmlFor={keyId}>API key (optional)</Label>
        <Input
          id={keyId}
          type="password"
          value={key}
          onChange={(event) => edit(setKey)(event.target.value)}
          autoComplete="off"
        />
        {moved && isSecretUnchanged(key) && <p className="text-sm text-warning">{KEY_LEFT_BEHIND}</p>}
        <p className="text-sm text-muted-foreground">{provider.keyHint}</p>
      </div>
      <ModelChoice
        id={modelId}
        placeholder={provider.defaultModel}
        value={model}
        models={models}
        quiet={form.attempt.data?.saved === false || form.attempt.isError}
        onChange={edit(setModel)}
      />
      <SaveButton
        replaces={replaces}
        disabled={form.attempt.isPending || !url.trim()}
        onClick={() => form.attempt.mutate(values())}
      />
      <Outcome form={form} inUseName={inUseName} />
    </div>
  );
}

function ModelChoice({
  id,
  placeholder,
  value,
  models,
  quiet,
  onChange,
}: {
  id: string;
  placeholder: string;
  value: string;
  models: ReturnType<typeof useCuratorModels>;
  quiet: boolean;
  onChange: (value: string) => void;
}): ReactNode {
  return (
    <div className="space-y-2">
      <Label htmlFor={id}>Model</Label>
      <ModelField
        id={id}
        value={value}
        placeholder={placeholder}
        models={models.data?.models ?? []}
        loading={models.isFetching}
        error={!quiet && (models.isError || models.data?.availability === "unavailable")}
        onChange={onChange}
      />
    </div>
  );
}
