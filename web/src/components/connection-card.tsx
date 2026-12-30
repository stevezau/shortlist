import { useMutation } from "@tanstack/react-query";
import { ExternalLink, PlugZap, Trash2, TriangleAlert } from "lucide-react";
import { type ReactNode, useEffect, useId, useRef, useState } from "react";

import { DisabledReason } from "@/components/disabled-reason";
import { MutationAlert } from "@/components/mutation-alert";
import { Segmented } from "@/components/fields/segmented";
import { useReportUnsaved } from "@/components/settings/unsaved";
import { Badge } from "@/components/ui/badge";
import { TestResult } from "@/components/test-result";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardHeader,
} from "@/components/ui/card";
import { ModelField } from "@/components/fields/model-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  isSecretUnchanged,
  SecretInput,
} from "@/components/ui/secret-input";
import { REDACTED } from "@/lib/constants";
import { api } from "@/lib/api";
import { SAVE_FAILED_MESSAGE, settingString } from "@/lib/format";
import { KEY_LEFT_BEHIND, savedKeyLeftBehind } from "@/lib/providers";
import { useCuratorModels, useResetSettings, useSaveSettings } from "@/lib/queries";
import { useDebouncedValue } from "@/lib/hooks/use-debounced-value";
import type { Settings, TestableService } from "@/lib/types";
import { cn } from "@/lib/utils";

type StatusTone = "ok" | "bad" | "warn" | "neutral";

const STATUS_TONES: Record<StatusTone, string> = {
  ok: "text-success",
  bad: "text-destructive-text",
  warn: "text-warning",
  neutral: "text-muted-foreground",
};

/** One editable field on a connection card. `showIf` hides it based on the other fields' values. */
export type ConnectionField =
  | {
      key: string;
      label: string;
      // "model" renders a native <select> dropdown of the AI provider's available models plus a
      // "Custom…" option that reveals a free-text override. Needs a sibling `curator.provider` field
      // on the same card so it knows whose models to list.
      kind: "text" | "password" | "model";
      placeholder?: string;
      /** One line under the input, for what the field is for or how to undo it. */
      hint?: string;
      showIf?: (values: Record<string, string>) => boolean;
      /** Optional "Get a key ↗" link shown by the field. A function receives the current field
          values so a provider-specific URL can be chosen (e.g. the AI curator's key link). */
      helpUrl?:
        string | ((values: Record<string, string>) => string | undefined);
      /** The link's text when the field holds something other than an API key. */
      helpLabel?: string;
      /** "model" only: what blank means, where that is not the provider's default model. */
      blankNote?: string;
      /** Save stays off while this is blank. */
      required?: boolean;
    }
  | {
      key: string;
      label: string;
      kind: "select";
      /** Static list, or a function of the current values when one choice narrows another — the
          providers offered for "my AI's own search" are not the ones offered for SearXNG, because
          local models have no search tool. A disabled option stays VISIBLE with its reason: hiding
          it makes people hunt for a control that was never there. */
      options:
        | { value: string; label: string }[]
        | ((values: Record<string, string>) => {
            value: string;
            label: string;
            disabled?: boolean;
            reason?: string;
          }[]);
      showIf?: (values: Record<string, string>) => boolean;
      /** One line under the buttons explaining the current choice. The buttons sit in a row, so a
          label long enough to carry the trade-off makes the row unreadable — this is where that
          detail goes instead. */
      hint?: (values: Record<string, string>) => string | undefined;
      /** Other field keys to clear when this one changes — e.g. switching AI provider clears the
          now-wrong saved model and key so the new provider's are entered fresh. A secret named here
          belongs to the saved choice: saving another choice without a new one removes it. */
      resets?: string[];
    };

/**
 * A connection to an external service: shows its status at a glance, tests it in place, and lets
 * the owner edit, add, or remove it right here as well as in the wizard.
 */
export function ConnectionCard({
  service,
  testId,
  autoTest = true,
  title,
  need = "optional",
  requires,
  purpose,
  glyph,
  settings,
  fields,
  summary,
  isSetUp,
  footnote,
  testLabel = "Test",
  testBlocked,
  idleLabel = "Not set up",
  setUpLabel = "Set up",
  base,
  fresh = false,
  replaces,
  removeKeys,
  headerExtra,
  editExtra,
  note,
  removable = true,
  testOf = "",
}: {
  service: TestableService;
  /** False for a service whose probe is too expensive to run unasked. The dot then stays amber
   *  (configured, untested) until Test is pressed. The provider's own web search is the case: its
   *  probe performs a REAL search, so auto-running it would bill a page load. */
  autoTest?: boolean;
  /** Stable identity for the card. Defaults to the service, which is right for every card whose
   *  service is fixed; the Web search card's service follows the chosen backend, so it passes its
   *  own — it is one card either way, and tests should not have to know which backend is selected. */
  testId?: string;
  title: string;
  /** Whether Shortlist works without this: a required service that isn't set up is a warning. */
  need?: "required" | "optional";
  /** A cost or precondition worth seeing BEFORE going to get a key — "Needs paid Trakt VIP". Given
      its own warning-toned line, because buried mid-sentence is exactly how someone ends up hunting
      for a key they cannot create (issue #73). */
  requires?: string;
  /** One sentence on what the service is for, shown whether or not it is set up. */
  purpose: string;
  /** The service's brand mark, shown in the logo tile. */
  glyph: ReactNode;
  settings: Settings;
  fields: ConnectionField[];
  /** One line of the saved config worth reading, such as its address. Never just that a key is saved. */
  summary: string;
  /** Whether something is on file, for a service with no line to show. Defaults to having a `summary`. */
  isSetUp?: boolean;
  /** Optional extra line shown under the card when idle — e.g. recent usage the owner should see. */
  footnote?: ReactNode;
  /** Wording for the test button, where the test is not a silent ping: the webhook's posts a message. */
  testLabel?: string;
  /** Why a test cannot be run now; the button is disabled and says so. */
  testBlocked?: string;
  /** The status and button of a service with nothing on file. */
  idleLabel?: string;
  setUpLabel?: string;
  /** What this card stands for that it has no field for, such as the provider of an address-only card. */
  base?: Record<string, string>;
  /** True when the saved connection is another card's. The form starts blank, `base` is saved with it,
   *  and the saved key is removed, never sent or reused. */
  fresh?: boolean;
  /** Said beside the button, and beside Save, before this card takes another's place. */
  replaces?: string;
  /** What Remove resets, where that is more than the fields. */
  removeKeys?: string[];
  /** A control that belongs to this service but is not part of connecting it (the webhook's alerts
   *  switch), shown on the header row beside the buttons. */
  headerExtra?: ReactNode;
  /** Another way to change the connection, above the fields while it is edited. It calls `changed` once saved. */
  editExtra?: (changed: () => void) => ReactNode;
  /** What the saved choice still lacks or should be told, shown while the card is closed. */
  note?: string;
  /** False where the connection has nothing on file to remove. */
  removable?: boolean;
  /** What a test result is about beyond the service. When it changes, the old result is forgotten. */
  testOf?: string;
}) {
  const test = useMutation({ mutationFn: () => api.testConnection(service) });
  const save = useSaveSettings();
  const reset = useResetSettings();
  const [editing, setEditing] = useState(false);
  const [testRequested, setTestRequested] = useState(false);
  // Idle-card "Remove" is a two-tap confirm: removing a connection is destructive (it wipes the
  // saved URL/key), so the first tap asks and the second commits — no accidental one-click wipe.
  const [confirmRemove, setConfirmRemove] = useState(false);
  const [values, setValues] = useState<Record<string, string>>(() =>
    initialValues(settings, fields, fresh ? base : undefined),
  );
  const fieldId = useId();
  const configured = isSetUp ?? Boolean(summary);
  // A saved secret belongs to the choice it was saved under (an API key to its provider). Once the
  // form picks another, it must not be shown, sent or kept as that choice's own.
  const orphaned = new Set(
    fields.flatMap((field) =>
      field.kind === "select" && (values[field.key] ?? "") !== settingString(settings, field.key)
        ? (field.resets ?? []).filter((key) => settingString(settings, key) === REDACTED)
        : [],
    ),
  );
  const form = { ...base, ...values };
  const addressMoved =
    !fresh && savedKeyLeftBehind(settings, form["curator.provider"] ?? "", form["curator.openai_base_url"] ?? "");
  if (addressMoved) orphaned.add("curator.api_key");
  if (fresh && settingString(settings, "curator.api_key") === REDACTED) orphaned.add("curator.api_key");

  // A "model" field shows the AI provider's available models in a real dropdown (plus a "Custom…"
  // escape hatch). The list is fetched for the provider + key CURRENTLY in the form (a redacted key
  // means "use the saved one"), so switching provider or typing a new key re-queries the right
  // models. The whole (provider, key, url) generation is debounced TOGETHER: the fetch fires only
  // once the form settles (the debounced snapshot matches what's on screen), so a provider switch can
  // never pair the old key with the new provider, and typing a key never refetches per keystroke.
  const provider = form["curator.provider"] ?? "";
  const enteredKey = form["curator.api_key"] ?? "";
  // A local/self-hosted server's "credential" is its URL, not a key.
  const enteredUrl = form["curator.openai_base_url"] ?? "";
  const hasModelField = fields.some((f) => f.kind === "model");
  const formGeneration = `${provider} ${enteredKey} ${enteredUrl}`;
  const settled = useDebouncedValue(formGeneration, 500) === formGeneration;
  const credential =
    provider === "openai_compatible" ? enteredUrl : enteredKey;
  const models = useCuratorModels(
    { provider, apiKey: enteredKey, ollamaUrl: enteredUrl },
    editing &&
      hasModelField &&
      Boolean(provider) &&
      provider !== "none" &&
      Boolean(credential) &&
      // With no key in the form the server uses the saved one, which would hand the old
      // provider's key to the new one.
      !(orphaned.has("curator.api_key") && !enteredKey) &&
      settled,
  );
  const modelOptions = models.data?.models ?? [];

  // Auto-test a configured connection once when the page opens, so the dot shows real green/red
  // without the owner clicking Test on every card. Only configured services probe (nothing to test
  // otherwise); it fires a single time per mount (or the first time setup completes).
  //
  // Tracks WHICH service it tested, not merely that it did: the Web search card's `service` follows
  // the chosen backend.
  const autoTested = useRef<string | null>(null);
  // What the last save wrote, until the `settings` prop shows it. The editor closes before the
  // settings query refreshes, and `service` is read from that prop, so probing earlier would test
  // the backend just replaced.
  const awaiting = useRef<Settings | null>(null);
  useEffect(() => {
    if (awaiting.current && !reflects(settings, awaiting.current, fields)) return;
    awaiting.current = null;
    if (autoTest && configured && autoTested.current !== service && !editing) {
      autoTested.current = service;
      test.mutate();
    }
  }, [autoTest, configured, editing, service, test, settings, fields]);

  const tested = useRef(testOf);
  const forgetTest = test.reset;
  useEffect(() => {
    if (tested.current === testOf) return;
    tested.current = testOf;
    forgetTest();
    setTestRequested(false);
  }, [testOf, forgetTest]);

  // The state in words, once. "Connected" only ever comes from a test that passed.
  const status: { label: string; tone: StatusTone } =
    test.isSuccess && test.data.ok
      ? { label: "Connected", tone: "ok" }
      : test.isSuccess || test.isError
        ? { label: "Connection failed", tone: "bad" }
        : configured
          ? { label: test.isPending ? "Checking…" : "Not tested yet", tone: "neutral" }
          : { label: idleLabel, tone: need === "required" ? "warn" : "neutral" };
  // A test the owner pressed answers in the server's own words, which then stand in for the status.
  const answered = testRequested && !editing && test.isSuccess && test.data.ok;

  const openEditor = () => {
    setValues(initialValues(settings, fields, fresh ? base : undefined));
    setEditing(true);
    save.reset();
  };

  const changes = () => {
    const payload: Settings = fresh ? { ...base } : {};
    for (const field of fields) {
      const value = values[field.key] ?? "";
      // A password left as the redacted placeholder OR left blank means "no change" — never wipe a
      // saved secret on Save. (Focusing a field clears its dots; saving without retyping must be a
      // no-op, not a delete.) Deleting a secret is done deliberately with Remove.
      // The exception is a secret whose choice just changed: kept, it would go to the new one. A blank
      // removes it; the placeholder is never sent.
      if (field.kind === "password" && isSecretUnchanged(value) && !(orphaned.has(field.key) && value === "")) {
        continue;
      }
      payload[field.key] = value;
    }
    return payload;
  };
  // Nothing to save until a field differs from what is on file, or from the blank form of a new connection.
  const before = initialValues(settings, fields, fresh ? base : undefined);
  const unchanged = fresh
    ? fields.every((field) => (values[field.key] ?? "") === before[field.key])
    : Object.entries(changes()).every(([key, value]) => value === settingString(settings, key));
  const missing = fields.some((field) => {
    if (field.kind === "select" || !field.required) return false;
    const value = values[field.key] ?? "";
    return value === "" || (value === REDACTED && orphaned.has(field.key));
  });

  useReportUnsaved(editing && !unchanged);

  const commit = () => {
    save.mutate(changes(), {
      onSuccess: (saved) => {
        setEditing(false);
        // Test what was just saved. The auto-test above fires once per mount, so it covers a
        // FIRST-time setup but not a REPLACED key: the card was already configured when the page
        // opened, so the dot kept showing the old key's green while the new one went untried. That
        // is the case that matters most — someone re-entering a key precisely because the old one
        // stopped working (a lapsed Trakt VIP, a rotated token) got no signal that it still doesn't.
        autoTested.current = null;
        awaiting.current = saved;
        test.reset();
      },
    });
  };

  // Removing a connection puts its settings back to their defaults rather than writing blanks over them:
  // a choice refuses a blank, and a blank header name would override the default one.
  const remove = () =>
    reset.mutate(
      removeKeys ?? fields.map((field) => field.key),
      {
        onSuccess: () => {
          setConfirmRemove(false);
          test.reset();
        },
      },
    );

  return (
    <Card
      data-testid={testId ?? `connection-${service}`}
      id={testId ?? `connection-${service}`}
      className="scroll-mt-32 rounded-none border-0 bg-transparent shadow-none md:scroll-mt-8"
    >
      <CardHeader className="px-4 py-4 sm:px-5">
        {/* On a phone the status sits under the name, so the buttons keep the same place on every card. */}
        <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
          <div className="flex min-w-32 flex-1 items-center gap-3">
            <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg border bg-elevated [&>svg]:h-4 [&>svg]:w-4">
              {glyph}
            </span>
            <h3 className="flex min-w-0 flex-col text-sm font-semibold leading-6 sm:flex-row sm:flex-wrap sm:gap-x-2">
              {title}
              {!answered && <span className={cn("font-normal", STATUS_TONES[status.tone])}>{status.label}</span>}
            </h3>
          </div>
          <div className="ml-auto flex shrink-0 flex-wrap items-center gap-3">
          {!editing && headerExtra}
          {!editing && replaces && <span className="text-sm text-muted-foreground">{replaces}</span>}
          {!editing &&
            (confirmRemove ? (
              // Inline confirm on the idle row — the destructive tap and its "keep it" escape sit
              // right where Remove was, so it never wipes a connection on a single click.
              <div className="space-y-1">
                <div className="flex items-center gap-2">
                  <span className="text-sm text-muted-foreground">Remove?</span>
                  <Button
                    variant="destructive"
                    size="sm"
                    onClick={remove}
                    loading={reset.isPending}
                  >
                    Remove
                  </Button>
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={() => setConfirmRemove(false)}
                    disabled={reset.isPending}
                  >
                    Keep
                  </Button>
                </div>
                {reset.isError && (
                  <MutationAlert error={reset.error} fallback="Remove failed." />
                )}
              </div>
            ) : configured ? (
              <div className="flex shrink-0 items-center gap-1.5">
                <Button variant="ghost" size="sm" onClick={openEditor}>
                  Edit
                </Button>
                <DisabledReason reason={testBlocked}>
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => { setTestRequested(true); test.mutate(); }}
                    loading={test.isPending}
                    disabled={Boolean(testBlocked)}
                  >
                    {!test.isPending && <PlugZap aria-hidden="true" />}
                    {testLabel}
                  </Button>
                </DisabledReason>
                {removable && <Button
                  variant="ghost"
                  size="icon"
                  aria-label={`Remove ${title} connection`}
                  className="text-muted-foreground hover:text-destructive-text"
                  onClick={() => {
                    reset.reset();
                    setConfirmRemove(true);
                  }}
                >
                  <Trash2 aria-hidden="true" />
                </Button>}
              </div>
            ) : (
              // Nothing to test until something is on file, so the only action is the one that
              // gets it there.
              <Button variant="outline" size="sm" className="shrink-0" onClick={openEditor}>
                {setUpLabel}
              </Button>
            ))}
          </div>
        </div>
        {(!configured || !editing) && <p className="max-w-prose text-sm text-muted-foreground sm:pl-11">{purpose}</p>}
        {configured && !editing && summary && <p className="break-words text-sm text-foreground sm:pl-11">{summary}</p>}
        {!editing && note && (
          <p className={cn("max-w-prose text-sm sm:pl-11", configured ? "text-warning" : "text-muted-foreground")}>{note}</p>
        )}
      </CardHeader>
      {(editing || testRequested || test.isError || (test.isSuccess && !test.data.ok) || footnote) && <CardContent className="px-4 pb-4 pt-0 sm:pl-16 sm:pr-5">
        {editing ? (
          <div className="space-y-3">
            {/* Seen when going to get a key, which is when it matters (issue #73) — not on the idle
                row, where it read as a warning about something not even set up. */}
            {requires && (
              <Badge variant="warning">
                <TriangleAlert aria-hidden className="h-3 w-3" />
                {requires}
              </Badge>
            )}
            {editExtra?.(() => {
              setEditing(false);
              test.mutate();
            })}
            {fields.map((field, i) => {
              if (field.showIf && !field.showIf(values)) return null;
              const id = `${fieldId}-${i}`;
              const helpUrl =
                field.kind === "select"
                  ? undefined
                  : typeof field.helpUrl === "function"
                    ? field.helpUrl(values)
                    : field.helpUrl;
              return (
                <div key={field.key} className="space-y-1.5">
                  <div className="flex items-center justify-between gap-2">
                    {/* A choice is a group of buttons, which names itself: no one control to point at. */}
                    {field.kind === "select" ? (
                      <span className="text-sm font-medium leading-none">{field.label}</span>
                    ) : (
                      <Label htmlFor={id}>{field.label}</Label>
                    )}
                    {helpUrl && (
                      <a
                        href={helpUrl}
                        target="_blank"
                        rel="noreferrer"
                        className="inline-flex items-center gap-0.5 text-xs font-medium text-primary underline-offset-2 hover:underline"
                      >
                        {("helpLabel" in field && field.helpLabel) || "Get a key"}
                        <ExternalLink className="h-3 w-3" aria-hidden="true" />
                      </a>
                    )}
                  </div>
                  {field.kind === "select" ? (
                    <>
                      <Segmented
                        ariaLabel={field.label}
                        value={values[field.key] ?? ""}
                        options={
                          typeof field.options === "function"
                            ? field.options(values)
                            : field.options
                        }
                        onChange={(v) =>
                          setValues((prev) => {
                            if (v === prev[field.key]) return prev;
                            const next = { ...prev, [field.key]: v };
                            // Clear now-stale sibling fields (e.g. the previous provider's model +
                            // key). Back on the saved choice, its own values are the right ones.
                            const back = v === settingString(settings, field.key);
                            for (const k of field.resets ?? []) next[k] = back ? settingString(settings, k) : "";
                            return next;
                          })
                        }
                      />
                      {field.hint?.(values) && (
                        <p className="text-sm text-muted-foreground">
                          {field.hint(values)}
                        </p>
                      )}
                    </>
                  ) : field.kind === "password" ? (
                    <>
                      <SecretInput
                        id={id}
                        placeholder={field.placeholder}
                        value={orphaned.has(field.key) && values[field.key] === REDACTED ? "" : (values[field.key] ?? "")}
                        saved={settingString(settings, field.key) === REDACTED && !orphaned.has(field.key)}
                        onChange={(v) =>
                          setValues((prev) => ({ ...prev, [field.key]: v }))
                        }
                      />
                      {field.key === "curator.api_key" && addressMoved && isSecretUnchanged(values[field.key] ?? "") && (
                        <p className="text-sm text-warning">{KEY_LEFT_BEHIND}</p>
                      )}
                    </>
                  ) : field.kind === "model" ? (
                    <ModelField
                      // Remount on provider switch so a left-open "Custom…" box resets to the dropdown.
                      key={provider}
                      id={id}
                      value={values[field.key] ?? ""}
                      placeholder={field.placeholder}
                      blankNote={field.blankNote}
                      models={modelOptions}
                      loading={models.isLoading}
                      error={models.isError || models.data?.availability === "unavailable"}
                      onChange={(v) =>
                        setValues((prev) => ({ ...prev, [field.key]: v }))
                      }
                    />
                  ) : (
                    <Input
                      id={id}
                      type="text"
                      placeholder={field.placeholder}
                      value={values[field.key] ?? ""}
                      onChange={(e) =>
                        setValues((prev) => ({
                          ...prev,
                          [field.key]: e.target.value,
                        }))
                      }
                    />
                  )}
                  {field.kind !== "select" && field.hint && (
                    <p className="text-sm text-muted-foreground">{field.hint}</p>
                  )}
                </div>
              );
            })}
            {save.isError && (
              <MutationAlert error={save.error} fallback={SAVE_FAILED_MESSAGE} />
            )}
            <div className="flex flex-wrap items-center gap-2 pt-1">
              {replaces && <span className="text-sm text-muted-foreground">{replaces}</span>}
              <Button size="sm" onClick={commit} loading={save.isPending} disabled={unchanged || missing}>
                Save
              </Button>
              <Button
                size="sm"
                variant="ghost"
                onClick={() => {
                  setEditing(false);
                  save.reset();
                }}
              >
                Cancel
              </Button>
            </div>
          </div>
        ) : test.isSuccess ? (
          // A passing background check is the status above; only the footnote opened this section.
          test.data.ok && !testRequested ? null : (
            <TestResult result={test.data} />
          )
        ) : test.isError ? (
          <TestResult error={test.error} />
        ) : null}
        {footnote && !editing && (
          <div className="mt-2 text-xs text-muted-foreground">{footnote}</div>
        )}
      </CardContent>}
    </Card>
  );
}

/** The saved values, or those of a new connection: `fresh` and blanks. */
function initialValues(
  settings: Settings,
  fields: ConnectionField[],
  fresh?: Record<string, string>,
): Record<string, string> {
  const out: Record<string, string> = {};
  for (const field of fields)
    out[field.key] = fresh ? (fresh[field.key] ?? "") : settingString(settings, field.key);
  return out;
}

/** Whether `settings` shows what a save wrote to these fields. A secret reads back masked, so only
 *  whether one is there can be compared. */
function reflects(settings: Settings, saved: Settings, fields: ConnectionField[]): boolean {
  return fields.every(({ key, kind }) => {
    if (!(key in saved)) return true;
    const shown = settingString(settings, key);
    const wrote = settingString(saved, key);
    return kind === "password" ? Boolean(shown) === Boolean(wrote) : shown === wrote;
  });
}
