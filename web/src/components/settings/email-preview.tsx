import { useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useEffect, useRef } from "react";
import { Link } from "react-router";

import { Segmented } from "@/components/fields/segmented";
import { MutationAlert } from "@/components/mutation-alert";
import { Field } from "@/components/settings/email-account";
import type { Form } from "@/components/settings/email-form";
import type { PreviewChoice, PreviewWidth, usePreview } from "@/components/settings/use-email-preview";
import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { nextRowRun } from "@/lib/dashboard-status";
import { queryKeys, useRecentRuns, useSchedule, useSendEmailDraft, useStartRun } from "@/lib/queries";
import type { findMissingSetup, SetupStep } from "@/lib/requests/watchlist-setup";
import type { EmailStatus, EmailTemplateProblem, EmailTestResult } from "@/lib/types";
import { problemText } from "@/lib/template-problem";
import { cn } from "@/lib/utils";
import { dayTime, midSentence } from "@/lib/when";

const TALLEST_PX = 20_000;

/** The email itself, drawn by the same code that sends it. It runs no script and takes no click or key. */
function EmailFrame({ html, title }: { html: string; title: string }) {
  const watching = useRef<(() => void) | null>(null);
  useEffect(() => () => watching.current?.(), []);
  // As tall as what it holds, which grows as its pictures arrive and as the page narrows.
  const fit = (frame: HTMLIFrameElement) => {
    const box = frame.parentElement;
    const doc = frame.contentDocument;
    const page = doc?.documentElement;
    const body = doc?.body;
    if (!box || !doc || !page || !body) return;
    // A scroll bar of its own would take width from the email, which makes it taller than was measured.
    page.style.overflow = "hidden";
    const measure = () => {
      // Measured with the frame at no height: a template sized in viewport heights would otherwise grow with every
      // height given to it. The card around it keeps its height meanwhile, so the page does not lose its scroll
      // position.
      box.style.height = `${box.offsetHeight}px`;
      frame.style.height = "0px";
      const height = Math.max(page.getBoundingClientRect().height, page.scrollHeight, body.scrollHeight);
      frame.style.height = `${Math.min(Math.ceil(height), TALLEST_PX)}px`;
      box.style.height = "";
    };
    measure();
    watching.current?.();
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(measure);
    observer?.observe(page);
    observer?.observe(body);
    // A page fixed to the frame's height does not resize when a picture loads inside it.
    doc.addEventListener("load", measure, true);
    watching.current = () => {
      observer?.disconnect();
      doc.removeEventListener("load", measure, true);
    };
  };
  return (
    <iframe
      title={title}
      srcDoc={html}
      sandbox="allow-same-origin"
      tabIndex={-1}
      scrolling="no"
      className="pointer-events-none block w-full border-0"
      onLoad={(event) => fit(event.currentTarget)}
    />
  );
}

/** What every preview answer has. Only the picks email has an inbox line of its own. */
export interface ShownEmail {
  subject: string;
  html: string;
  inbox_line?: string;
}

/** One person's email: who it is from in this page's own words, then the email as it would be sent. */
export function PreviewCard({
  preview,
  sender,
  address,
  width,
}: {
  preview: ShownEmail;
  sender: string;
  address: string | null;
  width: PreviewWidth;
}) {
  return (
    <div className={cn("overflow-hidden rounded-xl border bg-card", width === "phone" && "mx-auto max-w-[360px]")}>
      <div className="space-y-1 break-words border-b p-4 sm:px-5">
        <p className="font-semibold">{preview.subject}</p>
        {preview.inbox_line && <p className="text-sm">{preview.inbox_line}</p>}
        <p className="text-sm text-muted-foreground">
          From {sender}
          {address && ` <${address}>`}
        </p>
      </div>
      <EmailFrame html={preview.html} title={`The email: ${preview.subject}`} />
    </div>
  );
}

/**
 * Says that the email has no titles of a kind yet, when that changes, and offers a run to change it now.
 * `needs` is what must be switched on before a run would find any.
 */
export function NoTitlesYet({ children, needs }: { children: string; needs: Required<SetupStep> | null }) {
  const queryClient = useQueryClient();
  const schedule = useSchedule();
  const running = useRecentRuns().data?.find((run) => !run.finished_at);
  const startRun = useStartRun();
  const wasRunning = useRef(false);
  const isRunning = running !== undefined;
  useEffect(() => {
    if (wasRunning.current && !isRunning) void queryClient.invalidateQueries({ queryKey: queryKeys.emailPreviews });
    wasRunning.current = isRunning;
  }, [isRunning, queryClient]);

  const next = nextRowRun(schedule.data)?.at;
  return (
    <div className="space-y-3 rounded-xl border bg-card p-5 text-sm">
      <p>{children}</p>
      {needs ? (
        <p className="text-muted-foreground">
          <Link to={needs.to} className="underline underline-offset-4">
            {needs.text}
          </Link>
          , so your rows can look for some.
        </p>
      ) : running ? (
        <p className="text-muted-foreground">
          Your rows are running now, and this updates when they finish.{" "}
          <Link to={`/runs/${running.id}`} className="underline underline-offset-4">
            See the run
          </Link>
        </p>
      ) : (
        <>
          <p className="text-muted-foreground">
            Titles are picked each time your rows run.
            {next && ` The next run is ${midSentence(dayTime(next))}.`}
            {schedule.data && !next && " No row has a schedule yet."}
          </p>
          <Button variant="outline" size="sm" loading={startRun.isPending} onClick={() => startRun.mutate({})}>
            Run rows now
          </Button>
        </>
      )}
      {startRun.isError && <MutationAlert error={startRun.error} fallback="Couldn’t start the run. Try again." />}
    </div>
  );
}

/** The kinds of title chosen for the email that this person has none of, in words, or null. */
function missingTitles(name: string, form: Form, held: { ask: number; ready: number }): string | null {
  if (held.ask + held.ready === 0) return `There is nothing to suggest to ${name} yet, so they would get no email.`;
  if (form.count !== "0" && held.ask === 0)
    return `There is nothing for ${name} to request yet, so the email leaves that part out.`;
  if (form.readyCount !== "0" && held.ready === 0)
    return `Nothing in ${name}’s rows is ready for the email yet, so it leaves that part out.`;
  return null;
}

/** What a sent test says, whichever email it was. */
interface TestSend {
  isPending: boolean;
  data?: EmailTestResult;
  variables?: { userId: number };
  isError: boolean;
  error: unknown;
}

/**
 * Settings, Email, beside the form, for any of the three: whose email is shown, how wide, what is wrong with the
 * template, the email, and Send this to me.
 */
export function PreviewFrame({
  status,
  previewFor,
  shown,
  fromName,
  showEmail = true,
  test,
  onSend,
  below,
  after,
}: {
  status: EmailStatus;
  previewFor: PreviewChoice;
  shown: {
    preview: { isLoading: boolean; isError: boolean; error: unknown };
    email: ShownEmail | undefined;
    mistake: EmailTemplateProblem | null;
    unfilled: EmailTemplateProblem | null;
    checking: boolean;
  };
  /** The Sender name box as it stands. */
  fromName: string;
  /** False where the email would not be sent, so there is none to draw. */
  showEmail?: boolean;
  test: TestSend;
  onSend: (userId: number) => void;
  /** Shown under the email. */
  below?: ReactNode;
  /** Shown under Send this to me. */
  after?: ReactNode;
}) {
  const { candidates, person, choose, width, setWidth } = previewFor;
  const { preview, email, mistake, unfilled, checking } = shown;
  // Spaces collapsed as the message's own header has them.
  const sender = fromName.trim().replace(/\s+/g, " ") || status.default_sender_name;
  if (!person) return <p className="text-sm text-muted-foreground">There is nobody to preview the email for yet.</p>;
  const choice = candidates.length > 1;
  return (
    <section aria-labelledby="email-preview-heading" className="min-w-0 space-y-3">
      {/* With somebody to choose between, the box below already names them. */}
      <h3 id="email-preview-heading" className={choice ? "sr-only" : "font-semibold tracking-tight"}>
        What {person.name} gets
      </h3>
      <div className="flex flex-wrap items-end justify-between gap-3">
        {choice && (
          <Field id="email-preview-person" label="Preview for">
            <Select
              id="email-preview-person"
              value={person.user_id}
              onChange={(event) => choose(Number(event.target.value))}
            >
              {candidates.map((entry) => (
                <option key={entry.user_id} value={entry.user_id}>
                  {entry.name}
                </option>
              ))}
            </Select>
          </Field>
        )}
        <Segmented<PreviewWidth>
          ariaLabel="Preview width"
          value={width}
          options={[
            { value: "computer", label: "Computer" },
            { value: "phone", label: "Phone" },
          ]}
          onChange={setWidth}
        />
      </div>
      {preview.isLoading && <Skeleton className="h-64 w-full" />}
      {unfilled && (
        <p className="text-sm text-warning">
          {person.name} gets the Standard email, because your template can’t be filled in for them:{" "}
          {problemText(unfilled)}
        </p>
      )}
      {mistake &&
        (email ? (
          <p className="text-sm text-warning">This is from before the mistake in your template.</p>
        ) : (
          <p className="text-sm text-destructive-text">{problemText(mistake)}</p>
        ))}
      {email && showEmail && (
        <PreviewCard preview={email} sender={sender} address={status.connected_as} width={width} />
      )}
      {below}
      {preview.isError && <MutationAlert error={preview.error} fallback="Couldn’t build the preview." />}
      <div className="space-y-2">
        <Button
          type="button"
          variant="outline"
          size="sm"
          loading={test.isPending}
          disabled={!status.connected_as || mistake !== null || checking}
          onClick={() => onSend(person.user_id)}
        >
          Send this to me
        </Button>
        {/* An answer about one person is not shown under another's email. */}
        {test.data && test.variables?.userId === person.user_id && (
          <p role="status" className={cn("text-sm", test.data.ok ? "text-muted-foreground" : "text-destructive-text")}>
            {test.data.message}
          </p>
        )}
        {test.isError && <MutationAlert error={test.error} fallback="Couldn’t send it. Try again." />}
      </div>
      {after}
    </section>
  );
}

/** The picks email beside its form. */
export function Preview({
  status,
  previewFor,
  form,
  shown,
  findMissing,
  leftOut,
}: {
  status: EmailStatus;
  previewFor: PreviewChoice;
  form: Form;
  shown: ReturnType<typeof usePreview>;
  /** What must be switched on before a run looks for titles the server lacks. */
  findMissing: ReturnType<typeof findMissingSetup>;
  /** What must be switched on before the titles to request go too, while the email goes without them. */
  leftOut: SetupStep | null;
}) {
  const { email, live } = shown;
  const { person } = previewFor;
  const test = useSendEmailDraft();
  const wantsAsk = form.count !== "0";
  const wantsReady = form.readyCount !== "0";
  const held = email && { ask: email.titles.length, ready: email.ready.length };
  const missing = person && held && (wantsAsk || wantsReady) ? missingTitles(person.name, form, held) : null;
  return (
    <PreviewFrame
      status={status}
      previewFor={previewFor}
      shown={shown}
      fromName={form.fromName}
      showEmail={Boolean(held && held.ask + held.ready > 0)}
      test={test}
      onSend={(userId) => test.mutate({ userId, draft: live })}
      below={
        <>
          {missing && <NoTitlesYet needs={wantsReady ? null : findMissing}>{missing}</NoTitlesYet>}
          {leftOut?.to && (
            <p className="text-sm">
              The titles to request are left out for now.{" "}
              <Link to={leftOut.to} className="underline underline-offset-4">
                {leftOut.text}
              </Link>
              .
            </p>
          )}
        </>
      }
      after={
        wantsAsk && (
          <p className="text-sm text-muted-foreground">
            With an AI provider set, it picks the titles to request and words the reasons. It is told what they watched
            lately, never who they are.
          </p>
        )
      }
    />
  );
}
