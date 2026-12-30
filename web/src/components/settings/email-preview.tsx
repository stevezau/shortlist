import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { Button } from "@/components/ui/button";
import { nextRowRun } from "@/lib/dashboard-status";
import { queryKeys, useRecentRuns, useSchedule, useStartRun } from "@/lib/queries";
import type { SetupStep } from "@/lib/requests/watchlist-setup";
import type { EmailPreview } from "@/lib/types";
import { dayTime, midSentence } from "@/lib/when";

/** The email itself, drawn by the same code that sends it. It runs no script and takes no click or key. */
function EmailFrame({ html, title }: { html: string; title: string }) {
  const [height, setHeight] = useState(0);
  const watching = useRef<ResizeObserver | null>(null);
  useEffect(() => () => watching.current?.disconnect(), []);
  // As tall as what it holds, which grows as its pictures arrive and as the page narrows.
  const fit = (frame: HTMLIFrameElement) => {
    const page = frame.contentDocument?.documentElement;
    const body = frame.contentDocument?.body;
    if (!page || !body) return;
    // A scroll bar of its own would take width from the email, which makes it taller than was measured.
    page.style.overflow = "hidden";
    const measure = () => setHeight(Math.ceil(Math.max(page.getBoundingClientRect().height, body.scrollHeight)));
    measure();
    watching.current?.disconnect();
    watching.current = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(measure);
    watching.current?.observe(page);
    watching.current?.observe(body);
  };
  return (
    <iframe
      title={title}
      srcDoc={html}
      sandbox="allow-same-origin"
      tabIndex={-1}
      scrolling="no"
      className="pointer-events-none block w-full border-0"
      style={{ height }}
      onLoad={(event) => fit(event.currentTarget)}
    />
  );
}

/** One person's email: who it is from in this page's own words, then the email as it would be sent. */
export function PreviewCard({
  preview,
  sender,
  address,
}: {
  preview: EmailPreview;
  sender: string;
  address: string | null;
}) {
  return (
    <div className="overflow-hidden rounded-xl border bg-card">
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
