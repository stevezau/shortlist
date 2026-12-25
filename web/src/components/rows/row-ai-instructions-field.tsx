import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";

import { ErrorState } from "@/components/query-boundary";
import { AiModePicker, AiTextFields, PROMPT_CLASS } from "@/components/rows/ai-text-fields";
import { Skeleton } from "@/components/ui/skeleton";
import { api } from "@/lib/api";
import { joinList, settingString } from "@/lib/format";
import { queryKeys, useSettings } from "@/lib/queries";
import { recencySeed } from "@/lib/row-globals";
import type { AiInstructionsInert } from "@/lib/sources";
import type { AiInstructions } from "@/lib/types";
import { useDebouncedValue } from "@/lib/use-debounced-value";

const PREVIEW_DEBOUNCE_MS = 400;
const DEFAULTS_HREF = "/settings/defaults#sources";
const LINK_CLASS = "underline underline-offset-2 hover:text-foreground";

const PLACEHOLDERS_HINT = "You can use {count}, {year} and {last_year}.";

/** What the server adds after the system prompt. Native search has no results to add: the model
 *  searches for itself. */
const NATIVE_FOOTNOTE = "Then the person's 20 most recent watches are added, and the AI searches the web itself.";
const RESULTS_FOOTNOTE = "Then the person's 20 most recent watches and what the search found are added.";
/** The same for a row that also searches favourites or older watches: the whole history is described. */
const WIDE_NATIVE_FOOTNOTE =
  "Then the person's recent watches, favourites, older watches and ratings are added, and the AI searches the web itself.";
const WIDE_RESULTS_FOOTNOTE =
  "Then the person's recent watches, favourites, older watches and ratings are added, with what the search found.";

/** Native search also ends its user message by asking for release years, unless guidance replaces the default. */
const NEWER_LINE = " It ends by asking for titles released in the last two years.";
const OLDER_LINE = " It ends by asking for titles released before last year.";

/** The row's own setting for the preview request; omitted when it inherits, which the server reads itself. */
function rowRecency(recency: number | null): { recency?: number } {
  return recency === null ? {} : { recency };
}

/** The row's history counts and watch budget; a count it inherits is left to the server. */
export interface RowHistory {
  favourite_count: number | null;
  older_count: number | null;
  max_seeds: number | null;
}

function rowHistory(history: RowHistory): Partial<RowHistory> {
  return Object.fromEntries(Object.entries(history).filter(([, value]) => value !== null));
}

function footnote(backend: string, wide: boolean): string {
  if (backend === "native") return wide ? WIDE_NATIVE_FOOTNOTE : NATIVE_FOOTNOTE;
  return wide ? WIDE_RESULTS_FOOTNOTE : RESULTS_FOOTNOTE;
}

/** What that closing request says for a row's Recent releases; at 0 it asks for no years. */
function recencyLine(recency: number): string {
  if (recency === 0) return "";
  return recency > 0 ? NEWER_LINE : OLDER_LINE;
}

/** Source names the owner may not recognise, with what they do in plain words. */
const SOURCE_GLOSS: Record<string, string> = {
  "TMDB discover": "TMDB discover (popular titles in their favourite genres)",
};

/** Why nothing reads the instructions; null when the AI does, which needs no words. */
function backendNote(backend: string, inert: AiInstructionsInert): string | null {
  // With no AI provider nothing reads the instructions: Exa's titles are kept as found
  // (`candidates._titles_as_proposals`) and native and SearXNG search do not run at all.
  if (inert === "no_provider") {
    return backend === "exa"
      ? "With no AI provider, Exa's titles are used as found, so these instructions have no effect. Add an AI provider in Settings → Connections."
      : "AI web search needs an AI provider, so these instructions have no effect yet. Add one in Settings → Connections.";
  }
  if (inert === "no_native_search") {
    return "Your AI provider can't search the web itself, so these instructions have no effect. Choose Exa, SearXNG or Keenable in Settings → Connections.";
  }
  return null;
}

/**
 * A row's instructions for AI web search (#138): use the server-wide default, add to it, or replace
 * it. Shown only while the row uses AI web search (`visibleSettings`), and saved with the row.
 */
export function RowAiInstructionsField({
  value,
  onChange,
  otherSources,
  backend,
  inert,
  recency,
  history,
}: {
  value: AiInstructions;
  onChange: (next: AiInstructions) => void;
  /** Short names of the row's other sources, none of which read these instructions. */
  otherSources: string[];
  /** `llm_web.search_provider`: "native", "exa", "searxng" or "keenable". */
  backend: string;
  /** Why nothing reads the instructions under the current settings, or null when the AI does. */
  inert: AiInstructionsInert;
  /** The row's Recent releases; null inherits the server's setting. */
  recency: number | null;
  history: RowHistory;
}) {
  const [previewOpen, setPreviewOpen] = useState(false);
  const note = backendNote(backend, inert);

  return (
    <div className="space-y-3 border-t pt-4">
      <p className="text-sm font-medium">AI instructions</p>
      <p className="text-sm text-muted-foreground">
        What AI web search should look for in this row.
      </p>
      <AiModePicker value={value} onChange={onChange} ariaLabel="AI instructions" />

      {value.mode === "default" && <DefaultInstructions backend={backend} recency={recency} history={history} />}

      <AiTextFields
        value={value}
        onChange={onChange}
        blankText="Write the instructions, or choose Use the default."
        addNote="Added after the default instructions, for this row only."
        ownLabel="Your instructions"
        hint={PLACEHOLDERS_HINT}
        afterOwn={
          <div className="space-y-1 rounded-md border border-dashed p-3">
            <p className="text-sm font-medium">Shortlist always adds these</p>
            <p className="text-sm text-muted-foreground">
              Today&apos;s year, an instruction to search the web, each pick&apos;s title and release
              year, a rule to pick only released titles, and the reply format.
            </p>
          </div>
        }
      />

      {otherSources.length > 0 && (
        <p className="text-sm text-warning">
          {joinList(otherSources.map((name) => SOURCE_GLOSS[name] ?? name))} {otherSources.length === 1 ? "doesn't" : "don't"} read these
          instructions, so this row will be a mix.
        </p>
      )}
      {note && <p className="text-sm text-muted-foreground">{note}</p>}
      {value.mode !== "default" && (
        <p className="text-sm text-muted-foreground">
          Rows with different instructions can&apos;t share one AI web search, so this row may make
          its own AI call per person each run.
        </p>
      )}

      <details onToggle={(event) => setPreviewOpen(event.currentTarget.open)}>
        <summary className="cursor-pointer text-sm font-medium text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
          What&apos;s sent
        </summary>
        {previewOpen && (
          <div className="mt-3">
            <PromptPreview value={value} backend={backend} recency={recency} history={history} />
          </div>
        )}
      </details>
    </div>
  );
}

/** The instructions a row on the default gets: the owner's server-wide text, else the built-in wording. */
function DefaultInstructions({
  backend,
  recency,
  history,
}: {
  backend: string;
  recency: number | null;
  history: RowHistory;
}) {
  const settings = useSettings();
  const effective = recency ?? (settings.data ? recencySeed(settings.data) : null);
  const serverText = settings.data ? settingString(settings.data, "llm_web.instructions").trim() : "";
  // The server reads blank server-wide text as "use the built-in wording" (`resolve_guidance`).
  const needsBuiltin = settings.isSuccess && serverText === "";
  const builtin = useQuery({
    queryKey: queryKeys.webPromptPreviewBuiltin(backend, effective, rowHistory(history)),
    queryFn: () => api.previewWebPrompt({ ...rowRecency(recency), ...rowHistory(history) }),
    enabled: needsBuiltin,
  });

  let body;
  if (settings.isError || (needsBuiltin && builtin.isError)) {
    body = (
      <ErrorState
        compact
        error={settings.error ?? builtin.error}
        message="Couldn't load the default instructions."
        onRetry={() => void (settings.isError ? settings.refetch() : builtin.refetch())}
      />
    );
  } else if (settings.isPending || (needsBuiltin && builtin.isPending)) {
    body = <Skeleton className="h-4 w-full" />;
  } else {
    body = <pre className={PROMPT_CLASS}>{serverText || builtin.data?.builtin_guidance}</pre>;
  }

  return (
    <div className="space-y-2">
      {body}
      <p className="text-sm text-muted-foreground">
        Change the default in{" "}
        <Link to={DEFAULTS_HREF} className={LINK_CLASS}>
          Settings → Defaults → Title sources
        </Link>
        .
      </p>
    </div>
  );
}

/** The system prompt this row's AI web search would send, as the server builds it. */
function PromptPreview({
  value,
  backend,
  recency,
  history,
}: {
  value: AiInstructions;
  backend: string;
  recency: number | null;
  history: RowHistory;
}) {
  const settings = useSettings();
  const text = useDebouncedValue(value.text, PREVIEW_DEBOUNCE_MS);
  const effective = recency ?? (settings.data ? recencySeed(settings.data) : null);
  const preview = useQuery({
    queryKey: queryKeys.webPromptPreview(backend, value.mode, text, effective, rowHistory(history)),
    queryFn: () =>
      api.previewWebPrompt({
        ai_instructions: { mode: value.mode, text },
        ...rowRecency(recency),
        ...rowHistory(history),
      }),
    // The key carries the server's Recent releases, so asking before settings load would ask twice.
    enabled: !settings.isPending,
    // Keeps the last prompt on screen while the next one loads, rather than a skeleton per pause in typing.
    placeholderData: keepPreviousData,
  });

  if (preview.isError) {
    return (
      <ErrorState
        compact
        error={preview.error}
        message="Couldn't load the preview."
        onRetry={() => void preview.refetch()}
      />
    );
  }
  if (preview.isPending) return <Skeleton className="h-4 w-full" />;
  // The server drops that line when guidance replaces the default: a row's own text, or the server-wide text.
  const serverText = settings.data ? settingString(settings.data, "llm_web.instructions").trim() : "";
  const sendsRecency =
    preview.data.backend === "native" && settings.isSuccess && value.mode !== "own" && serverText === "";
  return (
    <div className="space-y-2">
      <pre className={PROMPT_CLASS}>{preview.data.system}</pre>
      <p className="text-sm text-muted-foreground">
        {footnote(preview.data.backend, preview.data.wide === true)}
        {sendsRecency && effective !== null && <span>{recencyLine(effective)}</span>}
      </p>
    </div>
  );
}
