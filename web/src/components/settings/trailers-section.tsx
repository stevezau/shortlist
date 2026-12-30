import { useState } from "react";
import { Link, useLocation } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { SavedIndicator } from "@/components/saved-indicator";
import { SettingsPanel, SettingsSection } from "@/components/settings/section-layout";
import { SettingDisclosure } from "@/components/settings/setting-disclosure";
import { useReportUnsaved } from "@/components/settings/unsaved";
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
  { key: "trailers.movie_path", label: "Folder for film clips, as Shortlist sees it", example: "/clips/films" },
  { key: "trailers.movie_plex_path", label: "The same folder, as Plex sees it", example: "/data/clips/films" },
  { key: "trailers.show_path", label: "Folder for TV clips, as Shortlist sees it", example: "/clips/tv" },
  { key: "trailers.show_plex_path", label: "The same folder, as Plex sees it", example: "/data/clips/tv" },
] as const;

const CLIP_LINES = [
  { key: "trailers.clip_heading", label: "First line", standard: "Not on this server yet", longest: 60 },
  { key: "trailers.clip_line", label: "Second line", standard: "Add it to your Watchlist to ask for it", longest: 120 },
] as const;

const ADD_ROW = "/rows/new?template=trailers";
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

/** How many clips there are, or what to do to get some, and what the last pass could not do. */
function OnFile({ status }: { status: TrailerStatus }) {
  return (
    <div className="space-y-1">
      {status.rows === 0 && (
        <p className="text-sm">
          Next:{" "}
          <Link to={ADD_ROW} className="underline underline-offset-4">
            add the row
          </Link>
          . Nobody sees anything until it is switched on.
        </p>
      )}
      <p className="text-sm text-muted-foreground">
        {status.films + status.shows > 0
          ? `Clips made: ${status.films} for films, ${status.shows} for TV.`
          : status.missing_on_file
            ? "No clips yet. Press Make the clips now."
            : "No clips yet. They are made for titles your rows found missing, so run your rows first, then press Make the clips now."}
      </p>
      {status.no_access > 0 && (
        <p className="text-sm text-warning">
          {status.no_access} {status.no_access === 1 ? "person has" : "people have"} no access to a clip library, so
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

/** What people get and why it is made of clips, beside the clip as it stands now. */
function WhatItIs({ form }: { form: Record<string, string> }) {
  const heading = useDebouncedValue(form["trailers.clip_heading"] ?? "", 400);
  const line = useDebouncedValue(form["trailers.clip_line"] ?? "", 400);
  return (
    <div className="grid gap-4 p-4 sm:grid-cols-2 sm:items-center sm:gap-6 sm:px-5">
      <img
        src={api.trailerClipUrl(heading, line)}
        alt={`The clip: ${heading || CLIP_LINES[0].standard}. ${line || CLIP_LINES[1].standard}`}
        width={1280}
        height={720}
        className="h-auto w-full rounded-lg border"
      />
      <div className="space-y-3 text-sm">
        <p>Each person gets their own row of titles they’d like. Pressing play on one shows this 8-second clip.</p>
        <p className="text-muted-foreground">
          Why a clip? Plex only lists a title that has a video file, so Shortlist makes a small one for each. They stay
          in two Plex libraries of their own, apart from your real films and shows.
        </p>
      </div>
    </div>
  );
}

function SetUpSteps() {
  return (
    <div className="space-y-3">
      <ol className="max-w-prose list-decimal space-y-2 pl-5 text-sm text-muted-foreground">
        <li>
          Make two empty folders, one for films and one for TV. Plex must be able to open them. If Shortlist runs in
          Docker, add both folders to its container as well.
        </li>
        <li>
          In Plex, add a library for each: Films to ask for, and TV to ask for. Share them with the people who should
          see the row. Switch off their Recently Added shelf, or every clip shows on the Home screen. Don’t let Overseerr scan them.
        </li>
        <li>
          Fill in the folders below, press Save, then press Check. If Shortlist runs in safe mode, first remove the{" "}
          <code className="font-mono">SHORTLIST_DRY_RUN</code> environment variable and restart it.
        </li>
        <li>
          <Link to={ADD_ROW} className="text-foreground underline underline-offset-4">
            Add the row
          </Link>
          . After your rows have run once, press Make the clips now. The row shows them after its next run.
        </li>
      </ol>
      <a
        href={DOCS_TRAILER_ROWS_URL}
        target="_blank"
        rel="noopener noreferrer"
        className="inline-block text-sm font-medium underline underline-offset-4"
      >
        Set up the two libraries, step by step
      </a>
    </div>
  );
}

/** Settings, Requests, Row in Plex: what it is, where its clips go, and the check that the libraries are safe to use. */
export function TrailersSection({ settings }: { settings: Settings }) {
  const [saved, setSaved] = useState(() => formFrom(settings));
  const [form, setForm] = useState(saved);
  const [justSaved, setJustSaved] = useState(false);
  const save = useSaveSettings();
  const check = useCheckTrailers();
  const prepare = usePrepareTrailers();
  // Read only while this tab is showing: every tab stays mounted.
  const status = useTrailerStatus(useLocation().pathname.startsWith("/settings/requests"));
  const preparing = status.data?.preparing === true;
  const needed = watchlistSetup(settings);
  const foldersSet = FIELDS.some((field) => Boolean(saved[field.key]));
  const reworded = CLIP_LINES.some((field) => Boolean(form[field.key]));
  const dirty = Object.keys(form).some((key) => form[key] !== saved[key]);
  useReportUnsaved(dirty);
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
      title="Row in Plex"
      description="The same idea as the email, but inside Plex: a row of films and shows your server doesn’t have. Use it as well as the email, or instead of it."
    >
      <SettingsPanel>
        <WhatItIs form={form} />
        {needed && (
          <p className="p-4 text-sm sm:px-5">
            <Link to={needed.to} className="underline underline-offset-4">
              {needed.text}
            </Link>
          </p>
        )}
        <SettingDisclosure title="Set it up" value={foldersSet ? "Folders saved" : "Not set up"}>
          <div className="space-y-5">
            <SetUpSteps />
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
              <Label htmlFor="trailers-max">Most clips kept at once</Label>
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
          </div>
        </SettingDisclosure>
        <SettingDisclosure title="Change what the clip says" value={reworded ? "Your words" : "Standard"}>
          <div className="space-y-4">
            <div className="grid gap-4 sm:grid-cols-2">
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
            </div>
            <p className="text-sm text-muted-foreground">Clips already made change the next time clips are made.</p>
          </div>
        </SettingDisclosure>
        <div className="space-y-4 p-4 sm:px-5">
          <div className="flex flex-wrap items-center gap-2">
            <Button onClick={submit} disabled={!dirty || !maxOk || save.isPending}>
              Save
            </Button>
            {foldersSet && (
              <>
                <Button variant="outline" onClick={() => check.mutate()} disabled={dirty || check.isPending}>
                  {check.isPending ? "Checking…" : "Check"}
                </Button>
                <Button variant="outline" onClick={() => prepare.mutate()} disabled={dirty || prepare.isPending || preparing}>
                  {preparing ? "Making clips…" : "Make the clips now"}
                </Button>
              </>
            )}
            <SavedIndicator show={justSaved} />
          </div>
          {save.isError && (
            <MutationAlert error={save.error} fallback="Couldn’t save. Nothing changed." onRetry={submit} />
          )}
          {check.isError && <MutationAlert error={check.error} fallback="Couldn’t check the folders." />}
          {prepare.isError && <MutationAlert error={prepare.error} fallback="Couldn’t start making the clips." />}
          {foldersSet && status.data?.safe_mode && (
            <p className="text-sm text-warning">Safe mode is on, so no clip is added or removed.</p>
          )}
          {check.data?.checks.length === 0 && (
            <p role="status" className="text-sm text-muted-foreground">
              Fill in both folders for films or for TV first.
            </p>
          )}
          {check.data?.checks.map((result) => <Result key={result.media} check={result} />)}
          {foldersSet && status.data && <OnFile status={status.data} />}
        </div>
      </SettingsPanel>
    </SettingsSection>
  );
}
