import { type ReactNode, useLayoutEffect, useRef, useState } from "react";
import { Link } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { EMAIL_NAMES, type EmailKind } from "@/components/settings/email-form";
import { EDITOR_LINE_PX, TemplateEditor } from "@/components/settings/email-template-editor";
import type { EmailTemplateState } from "@/components/settings/use-email-template";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Textarea } from "@/components/ui/textarea";
import { ApiError } from "@/lib/api";
import { aiConnected } from "@/lib/plans";
import { usePlans } from "@/lib/queries";
import { usesPlan } from "@/lib/rows/sources";
import { insertSnippet, lineStart, loopSnippet, type Snippet, valueSnippet } from "@/lib/template-insert";
import { textLinkClass } from "@/lib/text-link";
import type { EmailTemplate as TemplateInfo, EmailTemplateProblem, Settings } from "@/lib/types";
import { dayTime, midSentence } from "@/lib/when";

const PICKS_AI = {
  placeholder: "Bigger posters, our logo in the middle, and a line at the end about movie night",
  ideas: ["Two big posters on each line", "Dark, one title big at the top", "A short note with no pictures"],
};
const REQUEST_AI = {
  placeholder: "A green tick next to the headline, and a bigger poster",
  ideas: ["A bigger poster", "Dark, with the title big at the top", "A short note with no pictures"],
};

/** What "each title" is called in each email. */
const LOOPS: Record<EmailKind, { ready: string; ask: string }> = {
  picks: { ready: "each title ready to watch", ask: "each title to request" },
  asked: { ready: "each title ready to watch", ask: "each title they asked for" },
  arrived: { ready: "each title that arrived", ask: "each title to request" },
};

/** The picks email's box keeps the ids it has always had. */
const boxId = (kind: EmailKind) => (kind === "picks" ? "email-template" : `email-${kind}-template`);

/** A proxy that gives up on a slow answer leaves no sentence of the server's to show. */
function answerError(error: unknown): unknown {
  if (!(error instanceof ApiError) || (error.status !== 0 && error.status !== 504)) return error;
  return new ApiError(
    error.status,
    "The AI’s answer didn’t get back, so your template is unchanged. Try again. If it keeps happening, let your reverse proxy wait longer than 60 seconds.",
  );
}

function AskAI({
  kind,
  settings,
  template,
  empty,
}: {
  kind: EmailKind;
  settings: Settings;
  template: EmailTemplateState;
  empty: boolean;
}) {
  const id = `${boxId(kind)}-change`;
  const words = kind === "picks" ? PICKS_AI : REQUEST_AI;
  const plans = usePlans();
  const box = useRef<HTMLTextAreaElement>(null);
  const { ask, answer, change, setChange } = template;
  if (usesPlan(settings) && plans.isLoading) return <Skeleton className="h-24 w-full" />;
  // With the plan unread, the box stays and the server says what is wrong.
  if (!plans.isError && !aiConnected(settings, plans.data?.plan ?? null)) {
    return (
      <div className="space-y-2 rounded-lg border bg-card p-4 text-sm">
        <p>Connect an AI and you can say what to change in your own words.</p>
        <Link to="/settings/connections#connections-ai" className={textLinkClass}>
          Connect an AI
        </Link>
      </div>
    );
  }
  return (
    <div className="space-y-2">
      <label htmlFor={id} className="block text-sm font-medium">
        Tell the AI what to change
      </label>
      <Textarea
        ref={box}
        id={id}
        value={change}
        maxLength={1000}
        readOnly={ask.isPending}
        placeholder={words.placeholder}
        aria-describedby={`${id}-hint`}
        onChange={(event) => setChange(event.target.value)}
      />
      <div role="group" aria-label="Ideas" className="flex flex-wrap gap-2">
        {words.ideas.map((idea) => (
          <Button
            key={idea}
            type="button"
            variant="outline"
            size="sm"
            className="h-auto min-h-8 whitespace-normal text-left"
            disabled={ask.isPending}
            onClick={() => setChange(idea)}
          >
            {idea}
          </Button>
        ))}
      </div>
      <div className="flex flex-wrap items-center gap-3">
        <Button type="button" loading={ask.isPending} disabled={!change.trim() || empty} onClick={template.askAI}>
          {ask.isPending ? "Changing…" : "Change with AI"}
        </Button>
        <p id={`${id}-hint`} className="flex-1 basis-56 text-sm text-muted-foreground">
          It sees your template, never your people or what they watch.
        </p>
      </div>
      <div role="status">
        {answer && (
          <div className="flex flex-wrap items-center gap-3 rounded-lg border bg-card p-3 text-sm">
            <p className="min-w-0 flex-1 basis-40 break-words">{answer.said}</p>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => {
                template.undo();
                // This button goes with the note.
                box.current?.focus();
              }}
            >
              Undo
            </Button>
          </div>
        )}
      </div>
      {ask.isError && <MutationAlert error={answerError(ask.error)} fallback="Couldn’t change the template. Try again." />}
    </div>
  );
}

function ValueButton({ name, about, onClick }: { name: string; about: string; onClick: () => void }) {
  return (
    <li>
      <button
        type="button"
        className="h-full w-full rounded-md border border-border-strong bg-elevated px-2 py-1.5 text-left hover:bg-raised"
        onClick={onClick}
      >
        <span className="block break-words font-mono text-xs text-warning">{name}</span>
        <span className="block text-xs text-muted-foreground">{about}</span>
      </button>
    </li>
  );
}

function ValueGroup({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="space-y-2">
      <p className="text-sm font-medium">{title}</p>
      <ul className="grid gap-2 sm:grid-cols-2">{children}</ul>
    </div>
  );
}

function Values({ kind, info, insert }: { kind: EmailKind; info: TemplateInfo; insert: (snippet: Snippet) => void }) {
  // A request email has one of the two lists, which the server's values say.
  const has = (list: string) => kind === "picks" || info.values.some((value) => value.name === list);
  return (
    <div className="max-h-80 space-y-4 overflow-y-auto border-t bg-card p-3">
      <ValueGroup title="Anywhere">
        {info.values
          // The two lists print nothing by themselves: they are gone through, below.
          .filter((value) => value.name !== "ready" && value.name !== "ask")
          .map((value) => (
            <ValueButton
              key={value.name}
              name={value.name}
              about={value.description}
              onClick={() => insert(valueSnippet(value.name))}
            />
          ))}
      </ValueGroup>
      <ValueGroup title="For each title">
        {(["ready", "ask"] as const).filter(has).map((list) => (
          <ValueButton
            key={list}
            name={LOOPS[kind][list]}
            about="Goes inside once for each."
            onClick={() => insert(loopSnippet(list))}
          />
        ))}
        {info.title_values.map((value) => (
          <ValueButton
            key={value.name}
            name={`t.${value.name}`}
            about={value.description}
            onClick={() => insert(valueSnippet(`t.${value.name}`))}
          />
        ))}
      </ValueGroup>
    </div>
  );
}

function Versions({ template, goBack }: { template: EmailTemplateState; goBack: (source: string) => void }) {
  const entries = [
    ...template.snapshots.map((entry) => ({ key: `visit-${entry.id}`, label: entry.label, source: entry.template })),
    ...(template.info.data?.versions ?? []).map((entry, index) => ({
      key: `saved-${index}`,
      label: `Replaced ${midSentence(dayTime(entry.saved_at))}`,
      source: entry.template,
    })),
  ];
  return (
    <div className="max-h-64 overflow-y-auto border-t bg-card p-3">
      {entries.length === 0 ? (
        <p className="text-sm text-muted-foreground">Earlier versions show here once you change something.</p>
      ) : (
        <ul aria-label="Versions" className="space-y-2">
          {entries.map((entry) => (
            <li key={entry.key} className="flex flex-wrap items-center justify-between gap-2 text-sm">
              <span className="min-w-0 break-words">{entry.label}</span>
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={template.ask.isPending}
                onClick={() => goBack(entry.source)}
              >
                Go back to this
              </Button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** Settings, Email, "Look", with the owner's own template chosen: the AI box and the HTML. */
export function EmailTemplate({
  kind,
  settings,
  source,
  template,
  problem,
  stopLineAdded,
}: {
  kind: EmailKind;
  settings: Settings;
  /** The template as it stands in this email's box. */
  source: string;
  template: EmailTemplateState;
  problem: EmailTemplateProblem | null;
  /** The server put its own stop link at the end of the email, as the template has none. */
  stopLineAdded: boolean;
}) {
  const [open, setOpen] = useState<"values" | "versions" | null>(null);
  const editor = useRef<HTMLTextAreaElement>(null);
  const versionsButton = useRef<HTMLButtonElement>(null);
  const cursor = useRef<number | null>(null);
  useLayoutEffect(() => {
    if (cursor.current === null) return;
    editor.current?.focus();
    editor.current?.setSelectionRange(cursor.current, cursor.current);
    cursor.current = null;
  });

  const id = boxId(kind);
  const picks = kind === "picks";
  const { info } = template;
  const busy = template.ask.isPending;
  const toggle = (panel: "values" | "versions") => setOpen((current) => (current === panel ? null : panel));
  const insert = (snippet: Snippet) => {
    const box = editor.current;
    if (!box || busy) return;
    const next = insertSnippet(source, box.selectionStart, box.selectionEnd, snippet);
    cursor.current = next.cursor;
    template.edit(next.value);
  };
  const goToLine = (line: number) => {
    const box = editor.current;
    if (!box) return;
    const at = lineStart(source, line);
    box.focus();
    box.setSelectionRange(at, at);
    box.scrollTop = Math.max(0, (line - 4) * EDITOR_LINE_PX);
    box.scrollLeft = 0;
  };

  return (
    <div className="min-w-0 space-y-5 p-4 sm:px-5">
      <AskAI kind={kind} settings={settings} template={template} empty={!source} />
      {info.isError && (
        <MutationAlert error={info.error} fallback="Couldn’t load the template tools." onRetry={() => void info.refetch()} />
      )}
      <div className="space-y-2">
        <div className="min-w-0 overflow-hidden rounded-lg border border-border-strong">
          <div className="flex flex-wrap items-center justify-between gap-2 p-2">
            <div className="flex min-w-0 flex-wrap items-baseline gap-x-2 px-1">
              <label htmlFor={id} className="text-sm font-medium">
                HTML
              </label>
              {!picks && <p className="text-sm text-muted-foreground">Saved for “{EMAIL_NAMES[kind]}” only</p>}
            </div>
            <div className="flex flex-wrap gap-1">
              <Button
                type="button"
                variant="ghost"
                size="sm"
                aria-expanded={open === "values"}
                disabled={!info.data || busy}
                onClick={() => toggle("values")}
              >
                Insert a value
              </Button>
              <Button
                ref={versionsButton}
                type="button"
                variant="ghost"
                size="sm"
                aria-expanded={open === "versions"}
                onClick={() => toggle("versions")}
              >
                Versions
              </Button>
              {/* A request email has it above, under "Start from". */}
              {picks && (
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  disabled={!info.data || info.isPlaceholderData || busy}
                  onClick={template.startAgain}
                >
                  Start from Standard
                </Button>
              )}
            </div>
          </div>
          {open === "versions" && (
            <Versions
              template={template}
              goBack={(source) => {
                template.goBack(source);
                setOpen(null);
                // The button pressed goes with the list.
                versionsButton.current?.focus();
              }}
            />
          )}
          <TemplateEditor
            ref={editor}
            id={id}
            value={source}
            readOnly={busy}
            markedLine={problem?.line ?? null}
            describedBy={`${id}-status`}
            onChange={template.edit}
          />
          {open === "values" && info.data && <Values kind={kind} info={info.data} insert={insert} />}
        </div>
        <div id={`${id}-status`} role="status" className="text-sm">
          {problem ? (
            <p className="text-destructive-text">
              {problem.line !== null && (
                <>
                  <button type="button" className="underline underline-offset-4" onClick={() => goToLine(problem.line!)}>
                    Line {problem.line}
                  </button>
                  :{" "}
                </>
              )}
              {problem.message}
            </p>
          ) : (
            stopLineAdded && (
              <p className="text-muted-foreground">The template has no stop link, so Shortlist adds one at the end.</p>
            )
          )}
        </div>
        <p className="text-sm text-muted-foreground">
          {picks ? "What’s in it and Words" : "Words"} still apply. If the template can’t be filled in for someone, they
          get the Standard email and the Jobs page says so.
        </p>
      </div>
    </div>
  );
}
