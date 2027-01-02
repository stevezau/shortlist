import { type FormEvent, type ReactNode, useState } from "react";
import { useLocation } from "react-router";

import { CopyButton } from "@/components/copy-button";
import { MutationAlert } from "@/components/mutation-alert";
import { SavedIndicator } from "@/components/saved-indicator";
import { RequestEmails, RequestEmailsChoice } from "@/components/settings/request-emails";
import { SettingsPanel, SettingsSection } from "@/components/settings/section-layout";
import { SettingDisclosure } from "@/components/settings/setting-disclosure";
import { useReportUnsaved } from "@/components/settings/unsaved";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { api } from "@/lib/api";
import { plural } from "@/lib/format";
import { useDebouncedValue } from "@/lib/hooks/use-debounced-value";
import {
  useSaveSettings,
  useTrailerLook,
  useTrailerStatus,
  useTurnTrailersOff,
  useTurnTrailersOn,
} from "@/lib/queries";
import { emailsRequests } from "@/lib/request-emails";
import type { Settings, TrailerLook, TrailerStatus } from "@/lib/types";

const CLIP_LINES = [
  { key: "trailers.clip_heading", label: "First line", standard: "Not on this server yet", longest: 60 },
  { key: "trailers.clip_line", label: "Second line", standard: "Add it to your Watchlist to ask for it", longest: 120 },
] as const;

/** The libraries picked by key; "" leaves that kind out. */
interface Choice {
  films: string;
  shows: string;
}

const suggested = (look: TrailerLook): Choice => ({ films: look.film_library ?? "", shows: look.show_library ?? "" });

const titleOf = (libraries: TrailerLook["films"], key: string) => libraries.find((library) => library.key === key)?.title;

/** `emails` only ever switches the emails on. */
const request = (choice: Choice, folder: string, emails = false) => ({
  film_library: choice.films || null,
  show_library: choice.shows || null,
  folder,
  emails,
});

/** "**Movies** and **TV Shows**". */
function Names({ names }: { names: string[] }) {
  return names.map((name, index) => (
    <span key={index}>
      {index > 0 && " and "}
      <strong className="font-semibold">{name}</strong>
    </span>
  ));
}

function LibraryLine({ lead, names, open, onToggle }: { lead: string; names: string[]; open: boolean; onToggle: () => void }) {
  return (
    <p className="flex flex-wrap items-center gap-x-3 text-sm [overflow-wrap:anywhere]">
      <span>
        {lead} <Names names={names} />
      </span>
      <Button variant="link" size="sm" className="h-auto p-0" aria-expanded={open} onClick={onToggle}>
        {open ? "Cancel" : "Change"}
      </Button>
    </p>
  );
}

function LibrarySelects({ look, choice, onChange }: { look: TrailerLook; choice: Choice; onChange: (next: Choice) => void }) {
  const kinds = [
    { kind: "films", label: "Films", libraries: look.films },
    { kind: "shows", label: "TV", libraries: look.shows },
  ] as const;
  return (
    <div className="space-y-2">
      <div className="grid gap-4 sm:grid-cols-2">
        {kinds.map(({ kind, label, libraries }) => (
          <div key={kind} className="space-y-2">
            <Label htmlFor={`trailers-${kind}`}>{label}</Label>
            <Select
              id={`trailers-${kind}`}
              value={choice[kind]}
              onChange={(event) => onChange({ ...choice, [kind]: event.target.value })}
            >
              <option value="">None</option>
              {libraries.map((library) => (
                <option key={library.key} value={library.key}>
                  {library.title}
                </option>
              ))}
            </Select>
          </div>
        ))}
      </div>
      {!choice.films && !choice.shows && <p className="text-sm text-warning">Choose a library for films or for TV.</p>}
    </div>
  );
}

function Warnings({ needs }: { needs: string[] }) {
  return needs.map((need) => (
    <p key={need} className="text-sm text-warning">
      {need}
    </p>
  ));
}

function Problems({ status }: { status: TrailerStatus }) {
  return status.last?.problems.map((problem) => (
    <p key={problem} className="text-sm text-destructive-text [overflow-wrap:anywhere]">
      {problem}
    </p>
  ));
}

function ClipPicture({ heading, line }: { heading: string; line: string }) {
  const shownHeading = useDebouncedValue(heading, 400);
  const shownLine = useDebouncedValue(line, 400);
  return (
    <img
      src={api.trailerClipUrl(shownHeading, shownLine)}
      alt={`The clip: ${shownHeading || CLIP_LINES[0].standard}. ${shownLine || CLIP_LINES[1].standard}`}
      width={1280}
      height={720}
      className="h-auto w-full rounded-lg border"
    />
  );
}

/** With no folder both can open: the line to add to Docker, or the folder under the name Shortlist has for it. */
function NoFolder({
  look,
  given,
  checking,
  onCheck,
  onGiven,
}: {
  look: TrailerLook;
  given: string;
  checking: boolean;
  onCheck: () => void;
  onGiven: (folder: string) => void;
}) {
  const [typed, setTyped] = useState(given);
  const line = `${look.to_share}:${look.to_share}`;
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const folder = typed.trim();
    if (folder === given) onCheck();
    else onGiven(folder);
  };
  const check = (
    <Button variant="outline" size="sm" disabled={checking} onClick={onCheck}>
      {checking ? "Checking…" : "Check again"}
    </Button>
  );
  if (look.films.length + look.shows.length === 0)
    return (
      <div className="space-y-3 text-sm">
        <p>Your Plex server has no film or TV library. Add one in Plex, then check again.</p>
        {check}
      </div>
    );
  return (
    <div className="space-y-3 text-sm">
      {look.to_share ? (
        <>
          <p>
            Shortlist and Plex need one folder they can both open, and Shortlist must be able to write to it. Add this line to
            Shortlist’s Docker setup and restart it:
          </p>
          <div className="flex flex-wrap items-center gap-2">
            <code className="min-w-0 break-all rounded-md border bg-elevated px-2 py-1 font-mono">{line}</code>
            <CopyButton text={line} />
          </div>
          <p className="[overflow-wrap:anywhere]">
            If Plex runs in Docker too, copy the line Plex has for <code className="font-mono">{look.to_share}</code> instead.
          </p>
          <p>Any other folder works too, if both have it at the same path.</p>
        </>
      ) : (
        <p>Shortlist and Plex need one folder they can both open, and Shortlist must be able to write to it.</p>
      )}
      {given && !checking && (
        <p role="status" className="text-warning [overflow-wrap:anywhere]">
          Plex and Shortlist can’t both use {given}. Check the path.
        </p>
      )}
      {check}
      <details>
        <summary className="cursor-pointer text-muted-foreground">Shortlist can already open it under another name</summary>
        <form onSubmit={submit} className="mt-3 space-y-2">
          <Label htmlFor="trailers-folder">The folder as Shortlist sees it</Label>
          <div className="flex flex-wrap gap-2">
            <Input id="trailers-folder" className="max-w-sm" value={typed} onChange={(event) => setTyped(event.target.value)} />
            <Button type="submit" variant="outline" disabled={!typed.trim() || checking}>
              Use this folder
            </Button>
          </div>
        </form>
      </details>
    </div>
  );
}

/** The row while it is off: what was found, and the one button. */
function TurnOn({ active, emailAccount, settings }: { active: boolean; emailAccount: boolean; settings: Settings }) {
  const [given, setGiven] = useState("");
  const [picked, setPicked] = useState<Choice | null>(null);
  const [changing, setChanging] = useState(false);
  const [emails, setEmails] = useState(true);
  // Turning the row off leaves the emails on, so their own switches stay in reach.
  const [emailsOn] = useState(() => emailsRequests(settings));
  const look = useTrailerLook(given, active);
  const turnOn = useTurnTrailersOn();

  if (!look.data) {
    return look.isError ? (
      <MutationAlert error={look.error} fallback="Couldn’t look at your Plex server." onRetry={() => void look.refetch()} />
    ) : active ? (
      <Skeleton className="h-24 w-full" />
    ) : null;
  }
  const found = look.data;
  const choice = picked ?? suggested(found);
  const names = [titleOf(found.films, choice.films), titleOf(found.shows, choice.shows)].filter((name) => name !== undefined);
  const submit = () => turnOn.mutate(request(choice, given, emails && emailAccount && !emailsOn));
  const recheck = () => void look.refetch();
  const toggle = () => {
    setChanging(!changing);
    setPicked(null);
  };

  return (
    <div className="space-y-3">
      {found.folder ? (
        <>
          <p className="text-sm">✓ Found a folder Plex can open too</p>
          {names.length > 0 && (
            <LibraryLine lead="Goes in" names={names} open={changing} onToggle={toggle} />
          )}
          {(changing || names.length === 0) && <LibrarySelects look={found} choice={choice} onChange={setPicked} />}
          {!emailsOn && <RequestEmailsChoice settings={settings} account={emailAccount} checked={emails} onChange={setEmails} />}
        </>
      ) : (
        <NoFolder look={found} given={given} checking={look.isFetching} onCheck={recheck} onGiven={setGiven} />
      )}
      {emailsOn && <RequestEmails settings={settings} account={emailAccount} />}
      <Warnings needs={found.needs} />
      {found.folder && (
        <div className="flex flex-wrap gap-2">
          <Button onClick={submit} disabled={found.needs.length > 0 || names.length === 0 || turnOn.isPending}>
            {turnOn.isPending ? "Turning on…" : "Turn on"}
          </Button>
          {found.needs.length > 0 && (
            <Button variant="outline" disabled={look.isFetching} onClick={recheck}>
              {look.isFetching ? "Checking…" : "Check again"}
            </Button>
          )}
        </div>
      )}
      {turnOn.isError && <MutationAlert error={turnOn.error} fallback="Couldn’t turn on the Titles to ask for row." onRetry={submit} />}
      {look.isError && <MutationAlert error={look.error} fallback="Couldn’t look at your Plex server." onRetry={recheck} />}
    </div>
  );
}

function ClipCount({ status }: { status: TrailerStatus }) {
  const total = status.films + status.shows;
  const listed = total - status.waiting;
  let words: ReactNode = null;
  if (listed > 0) {
    // The split counts the waiting clips too, so it only matches the total when none are waiting.
    const split = status.waiting === 0 && status.films > 0 && status.shows > 0;
    words =
      plural(listed, "clip") +
      " in Plex" +
      (split ? `: ${plural(status.films, "film")}, ${plural(status.shows, "show")}` : "");
  } else if (status.preparing) words = "Choosing titles and making the first clips. With many people this can take half an hour.";
  else if (total === 0)
    words = status.missing_on_file
      ? "No clips yet."
      : "Clips are made after your rows have run once, for the titles they find missing.";
  return (
    <>
      {words && <p className="text-sm">{words}</p>}
      {status.waiting > 0 && (
        <p className="text-sm text-muted-foreground">
          {status.waiting}
          {listed > 0 ? " more" : status.waiting === 1 ? " clip" : " clips"} {status.waiting === 1 ? "is" : "are"} waiting for
          Plex to list {status.waiting === 1 ? "it" : "them"}.
        </p>
      )}
    </>
  );
}

/** Changes the libraries of a row that is on. Asks Plex only once opened. */
function OnLibraries({ status, active }: { status: TrailerStatus; active: boolean }) {
  const [changing, setChanging] = useState(false);
  const [picked, setPicked] = useState<Choice | null>(null);
  const look = useTrailerLook("", active && changing);
  const turnOn = useTurnTrailersOn();
  const inUse = look.data ? suggested(look.data) : null;
  const choice = picked ?? inUse;
  const changed =
    changing && picked !== null && inUse !== null && (picked.films !== inUse.films || picked.shows !== inUse.shows);
  useReportUnsaved(changed);
  const close = () => {
    setChanging(false);
    setPicked(null);
    turnOn.reset();
  };
  const submit = () => {
    if (choice) turnOn.mutate(request(choice, ""), { onSuccess: close });
  };

  return (
    <div className="space-y-3">
      <LibraryLine lead="In" names={status.libraries} open={changing} onToggle={() => (changing ? close() : setChanging(true))} />
      {changing && !look.data && !look.isError && <Skeleton className="h-16 w-full" />}
      {changing && look.isError && (
        <MutationAlert error={look.error} fallback="Couldn’t look at your Plex server." onRetry={() => void look.refetch()} />
      )}
      {changing && look.data && choice && (
        <>
          <LibrarySelects look={look.data} choice={choice} onChange={setPicked} />
          <Warnings needs={look.data.needs} />
          <Button
            onClick={submit}
            disabled={!changed || look.data.needs.length > 0 || (!choice.films && !choice.shows) || turnOn.isPending}
          >
            Save
          </Button>
        </>
      )}
      {turnOn.isError && <MutationAlert error={turnOn.error} fallback="Couldn’t change the libraries." onRetry={submit} />}
    </div>
  );
}

function TurnOff() {
  const [asking, setAsking] = useState(false);
  const turnOff = useTurnTrailersOff();
  const confirm = () => {
    setAsking(false);
    turnOff.mutate();
  };
  return (
    <div className="space-y-3 p-4 sm:px-5">
      <Button variant="outline" className="h-auto whitespace-normal py-2" disabled={turnOff.isPending} onClick={() => setAsking(true)}>
        Turn off and remove the clips
      </Button>
      {turnOff.isError && <MutationAlert error={turnOff.error} fallback="Couldn’t turn off the Titles to ask for row." onRetry={confirm} />}
      <Dialog open={asking} onOpenChange={setAsking}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Turn off the Titles to ask for row?</DialogTitle>
            <DialogDescription>
              The row disappears for everyone, and every clip and the clips folder are removed. People’s Watchlists are not
              touched.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setAsking(false)}>
              Keep it on
            </Button>
            <Button onClick={confirm}>Turn off and remove</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

const formFrom = (settings: Settings): Record<string, string> =>
  Object.fromEntries(CLIP_LINES.map((field) => [field.key, String(settings[field.key] ?? "")]));

/** Settings, Requests, Titles to ask for: one button to turn it on, and what it is doing once it is. */
export function TrailersSection({ settings }: { settings: Settings }) {
  const [saved, setSaved] = useState(() => formFrom(settings));
  const [form, setForm] = useState(saved);
  const [justSaved, setJustSaved] = useState(false);
  const save = useSaveSettings();
  // Read only while this tab is showing: every tab stays mounted.
  const active = useLocation().pathname.startsWith("/settings/requests");
  const status = useTrailerStatus(active);
  const data = status.data;
  const heading = form["trailers.clip_heading"] ?? "";
  const line = form["trailers.clip_line"] ?? "";
  const reworded = CLIP_LINES.some((field) => Boolean(form[field.key]));
  const dirty = Object.keys(form).some((key) => form[key] !== saved[key]);
  useReportUnsaved(dirty);

  const set = (key: string, value: string) => {
    setJustSaved(false);
    setForm((current) => ({ ...current, [key]: value }));
  };
  const submit = () =>
    save.mutate(
      Object.fromEntries(
        Object.entries(form)
          .filter(([key, value]) => value !== saved[key])
          .map(([key, value]) => [key, value.trim()]),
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
      title="Titles to ask for"
      aside={data && <span className="text-sm text-muted-foreground">{data.on ? "On" : "Off"}</span>}
      description="A row in Plex of films and shows your server doesn’t have. People ask for one by adding it to their Watchlist."
    >
      <SettingsPanel>
        {!data ? (
          <div className="p-4 sm:px-5">
            {status.isError ? (
              <MutationAlert error={status.error} fallback="Couldn’t read the Titles to ask for row." onRetry={() => void status.refetch()} />
            ) : (
              active && <Skeleton className="h-40 w-full" />
            )}
          </div>
        ) : data.on ? (
          <>
            <div className="space-y-3 p-4 sm:px-5">
              <ClipCount status={data} />
              <OnLibraries status={data} active={active} />
              {data.no_access > 0 && (
                <p className="text-sm text-warning">
                  {plural(data.no_access, "person", "people")} can’t open {data.libraries.join(" or ")}, so they don’t get the
                  row. Share a library with them in Plex.
                </p>
              )}
              <Problems status={data} />
              <RequestEmails settings={settings} account={data.email_account} />
              {data.safe_mode && <p className="text-sm text-warning">Safe mode is on, so no clip is added or removed.</p>}
              {data.paused && <p className="text-sm text-warning">Shortlist is paused, so no clip is added or removed.</p>}
            </div>
            <SettingDisclosure title="Change what the clip says" value={reworded ? "Your words" : "Standard"}>
              <div className="space-y-4">
                <div className="max-w-sm">
                  <ClipPicture heading={heading} line={line} />
                </div>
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
                <div className="flex flex-wrap items-center gap-2">
                  <Button onClick={submit} disabled={!dirty || save.isPending}>
                    Save
                  </Button>
                  <SavedIndicator show={justSaved} />
                </div>
                {save.isError && (
                  <MutationAlert error={save.error} fallback="Couldn’t save. Nothing changed." onRetry={submit} />
                )}
              </div>
            </SettingDisclosure>
            <TurnOff />
          </>
        ) : (
          <>
            <div className="grid gap-4 p-4 sm:grid-cols-2 sm:items-center sm:gap-6 sm:px-5">
              <ClipPicture heading={heading} line={line} />
              <p className="text-sm">
                Each person gets their own row of titles they’d like. Pressing play on one shows this 8-second clip.
              </p>
            </div>
            <div className="space-y-3 p-4 sm:px-5">
              {data.removing && (
                <>
                  <p role="status" className="text-sm">
                    {data.paused ? "Shortlist is paused, so the clips are removed after you resume it." : "Removing the clips…"}
                  </p>
                  <Problems status={data} />
                </>
              )}
              <TurnOn active={active} emailAccount={data.email_account} settings={settings} />
            </div>
          </>
        )}
      </SettingsPanel>
    </SettingsSection>
  );
}
