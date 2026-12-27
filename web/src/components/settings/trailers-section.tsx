import { useState } from "react";
import { Link, useLocation } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { SavedIndicator } from "@/components/saved-indicator";
import { SettingsPanel, SettingsSection } from "@/components/settings/section-layout";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { api } from "@/lib/api";
import { useDebouncedValue } from "@/lib/hooks/use-debounced-value";
import { useCheckTrailers, usePrepareTrailers, useSaveSettings, useTrailerStatus } from "@/lib/queries";
import { watchlistSetup } from "@/lib/requests/watchlist-setup";
import { DOCS_TRAILER_ROWS_URL } from "@/lib/support";
import type { Settings, TrailerChecks, TrailerStatus } from "@/lib/types";

const FIELDS = [
  { key: "trailers.movie_path", label: "Film trailers folder, as Shortlist sees it", example: "/trailers/films" },
  { key: "trailers.movie_plex_path", label: "The same folder, as Plex sees it", example: "/data/trailers/films" },
  { key: "trailers.show_path", label: "TV trailers folder, as Shortlist sees it", example: "/trailers/tv" },
  { key: "trailers.show_plex_path", label: "The same folder, as Plex sees it", example: "/data/trailers/tv" },
] as const;

const CLIP_LINES = [
  { key: "trailers.clip_heading", label: "First line", standard: "Not on this server yet", longest: 60 },
  { key: "trailers.clip_line", label: "Second line", standard: "Add it to your Watchlist to ask for it", longest: 120 },
] as const;

const MAX_KEY = "trailers.max_titles";
/** The most the server accepts for `MAX_KEY`. */
const MAX_LIMIT = 500;

function formFrom(settings: Settings): Record<string, string> {
  return {
    ...Object.fromEntries([...FIELDS, ...CLIP_LINES].map((field) => [field.key, String(settings[field.key] ?? "")])),
    [MAX_KEY]: String(settings[MAX_KEY] ?? 100),
  };
}

function Result({ check }: { check: TrailerChecks["checks"][number] }) {
  return (
    <div className="space-y-1">
      <p className="text-sm font-medium">
        {check.media === "movie" ? "Films" : "TV"}: {check.ok ? "ready" : "not ready"}
      </p>
      <ul className="space-y-1">
        {check.steps.map((step) => (
          <li key={step.label} className={step.ok ? "text-sm text-muted-foreground" : "text-sm text-destructive-text"}>
            {step.ok ? "✓" : "✗"} {step.label}
            {step.message && `. ${step.message}`}
          </li>
        ))}
      </ul>
      {check.notes.map((note) => (
        <p key={note} className="text-sm text-warning">
          {note}
        </p>
      ))}
    </div>
  );
}

function OnFile({ status, foldersSet }: { status: TrailerStatus; foldersSet: boolean }) {
  return (
    <div className="space-y-1">
      <p className="text-sm text-muted-foreground">
        {status.films + status.shows > 0
          ? `Trailers on disk: ${status.films} film, ${status.shows} TV.`
          : !foldersSet
            ? "No trailers yet. Fill in the folders first."
            : status.missing_on_file
            ? "No trailers yet. Press Prepare trailers now."
            : "No trailers yet. They come from titles your rows found missing, so run your rows first, then press Prepare trailers now."}
      </p>
      {status.no_access > 0 && (
        <p className="text-sm text-warning">
          {status.no_access} {status.no_access === 1 ? "person has" : "people have"} no access to a trailer library, so
          they don’t get the row. Share it with them in Plex.
        </p>
      )}
      {status.last?.problems.map((problem) => (
        <p key={problem} className="text-sm text-destructive-text">
          {problem}
        </p>
      ))}
    </div>
  );
}

/** The two lines the clip shows, and the clip as it stands now. */
function ClipWords({ form, set }: { form: Record<string, string>; set: (key: string, value: string) => void }) {
  const heading = useDebouncedValue(form["trailers.clip_heading"] ?? "", 400);
  const line = useDebouncedValue(form["trailers.clip_line"] ?? "", 400);
  return (
    <fieldset className="space-y-3">
      <legend className="text-sm font-semibold">What the clip says</legend>
      <div className="grid gap-4 sm:grid-cols-2">
        <div className="space-y-4">
          {CLIP_LINES.map((field) => (
            <div key={field.key} className="space-y-2">
              <Label htmlFor={field.key}>{field.label}</Label>
              <Input
                id={field.key}
                value={form[field.key]}
                maxLength={field.longest}
                placeholder={field.standard}
                onChange={(event) => set(field.key, event.target.value)}
              />
            </div>
          ))}
          <p className="text-sm text-muted-foreground">Clips already made change when trailers are next prepared.</p>
        </div>
        <img
          src={api.trailerClipUrl(heading, line)}
          alt={`The clip: ${heading || CLIP_LINES[0].standard}. ${line || CLIP_LINES[1].standard}`}
          width={1280}
          height={720}
          className="h-auto w-full rounded-lg border"
        />
      </div>
    </fieldset>
  );
}

/** Settings, Let people ask, Trailers: where the stand-in clips go, and the check that the libraries are safe to use. */
export function TrailersSection({ settings }: { settings: Settings }) {
  const [saved, setSaved] = useState(() => formFrom(settings));
  const [form, setForm] = useState(saved);
  const [justSaved, setJustSaved] = useState(false);
  const save = useSaveSettings();
  const check = useCheckTrailers();
  const prepare = usePrepareTrailers();
  // Read only while this tab is showing: every tab stays mounted.
  const status = useTrailerStatus(useLocation().pathname.endsWith("/ask"));
  const preparing = status.data?.preparing === true;
  const needed = watchlistSetup(settings);
  const foldersSet = FIELDS.some((field) => Boolean(settings[field.key]));
  const dirty = Object.keys(form).some((key) => form[key] !== saved[key]);
  const max = Number(form[MAX_KEY]);
  const maxOk = max >= 1 && max <= MAX_LIMIT;

  const set = (key: string, value: string) => {
    setJustSaved(false);
    setForm((current) => ({ ...current, [key]: value }));
  };
  const submit = () =>
    save.mutate(
      Object.fromEntries(
        Object.entries(form)
          .filter(([key, value]) => value !== saved[key])
          .map(([key, value]) => [key, key === MAX_KEY ? Number(value) : value.trim()]),
      ) as Settings,
      {
        onSuccess: () => {
          setSaved(form);
          setJustSaved(true);
        },
      },
    );

  return (
    <SettingsSection
      id="trailers"
      title="Trailers in Plex"
      description="A row in Plex of films and shows your server doesn’t have. Each is an 8-second clip that says how to ask for it."
    >
      <SettingsPanel>
        <div className="space-y-5 p-4 sm:px-5">
          {needed && (
            <p className="text-sm">
              <Link to={needed.to} className="underline underline-offset-4">
                {needed.text}
              </Link>
            </p>
          )}
          {/* Open until the folders are saved and a trailer row is on, which is every step done. */}
          <details open={!foldersSet || !status.data?.rows} className="space-y-3">
            <summary className="w-fit cursor-pointer text-sm font-semibold">Set it up once</summary>
            <ol className="max-w-prose list-decimal space-y-2 pl-5 text-sm text-muted-foreground">
              <li>
                Make two empty folders, one for films and one for TV. Plex must be able to open them. If Shortlist runs in
                Docker, add both folders to its container as well.
              </li>
              <li>
                In Plex, add a library for each: Trailers and TV trailers. Share them with the people who should see the
                row. Switch off their Recently Added shelf, or every clip shows on Home. Don’t let Overseerr scan them.
              </li>
              <li>Fill in the folders below, press Save trailers, then Check.</li>
              <li>
                <Link to="/rows/new?template=trailers" className="text-foreground underline underline-offset-4">
                  Add the trailer row
                </Link>
                . After your rows have run once, press Prepare trailers now. The row shows its trailers after its next run.
              </li>
            </ol>
            <a
              href={DOCS_TRAILER_ROWS_URL}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-block text-sm font-medium underline underline-offset-4"
            >
              Set up trailer libraries, step by step
            </a>
          </details>
          <div className="grid gap-4 sm:grid-cols-2 sm:items-end">
            {FIELDS.map((field) => (
              <div key={field.key} className="space-y-2">
                <Label htmlFor={field.key}>{field.label}</Label>
                <Input
                  id={field.key}
                  value={form[field.key]}
                  placeholder={field.example}
                  onChange={(event) => set(field.key, event.target.value)}
                />
              </div>
            ))}
          </div>
          <div className="space-y-2">
            <Label htmlFor="trailers-max">Most trailers on disk</Label>
            <Input
              id="trailers-max"
              className="w-28"
              inputMode="numeric"
              value={form[MAX_KEY]}
              onChange={(event) => set(MAX_KEY, event.target.value.replace(/\D/g, ""))}
              aria-invalid={!maxOk}
              aria-describedby={maxOk ? undefined : "trailers-max-problem"}
            />
            {!maxOk && (
              <p id="trailers-max-problem" className="text-sm text-destructive-text">
                Enter a number from 1 to {MAX_LIMIT}.
              </p>
            )}
          </div>
          <ClipWords form={form} set={set} />
          <div className="flex flex-wrap items-center gap-2">
            <Button onClick={submit} disabled={!dirty || !maxOk || save.isPending}>
              Save trailers
            </Button>
            <Button variant="outline" onClick={() => check.mutate()} disabled={dirty || check.isPending}>
              {check.isPending ? "Checking…" : "Check"}
            </Button>
            <Button variant="outline" onClick={() => prepare.mutate()} disabled={dirty || prepare.isPending || preparing}>
              {preparing ? "Preparing…" : "Prepare trailers now"}
            </Button>
            <SavedIndicator show={justSaved} />
          </div>
          {save.isError && (
            <MutationAlert error={save.error} fallback="Couldn’t save. Nothing changed." onRetry={submit} />
          )}
          {check.isError && <MutationAlert error={check.error} fallback="Couldn’t check the folders." />}
          {prepare.isError && <MutationAlert error={prepare.error} fallback="Couldn’t start preparing." />}
          {status.data?.safe_mode && <p className="text-sm text-warning">Safe mode is on, so no trailer is added or removed.</p>}
          {check.data?.checks.length === 0 && (
            <p role="status" className="text-sm text-muted-foreground">
              Fill in both folders for films or for TV first.
            </p>
          )}
          {check.data?.checks.map((result) => <Result key={result.media} check={result} />)}
          {status.data && <OnFile status={status.data} foldersSet={foldersSet} />}
        </div>
      </SettingsPanel>
    </SettingsSection>
  );
}
