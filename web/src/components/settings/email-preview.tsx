import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { Link } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { TitlePoster } from "@/components/title-poster";
import { Button } from "@/components/ui/button";
import { nextRowRun } from "@/lib/dashboard-status";
import { queryKeys, useRecentRuns, useSchedule, useStartRun } from "@/lib/queries";
import type { SetupStep } from "@/lib/requests/watchlist-setup";
import type { EmailPreview, EmailPreviewTitle } from "@/lib/types";
import { cn } from "@/lib/utils";
import { dayTime, midSentence } from "@/lib/when";

function Paragraphs({ text, className }: { text: string; className?: string }) {
  return text.split("\n").map((line, index) => (
    <p key={index} className={cn("text-[15px] leading-6", className)}>
      {line}
    </p>
  ));
}

function Titles({
  titles,
  button,
  more,
  dark = false,
}: {
  titles: EmailPreviewTitle[];
  button: string;
  more: string;
  dark?: boolean;
}) {
  return (
    <ul>
      {titles.map((title) => (
        <li key={`${title.media}-${title.title}-${title.year}`} className="flex gap-4 border-t border-[#e2e2e6] py-4">
          {title.rating_key ? (
            <TitlePoster ratingKey={title.rating_key} className="h-24 w-16 rounded-md border-0 sm:h-24 sm:w-16" />
          ) : title.poster_url ? (
            <img src={title.poster_url} alt="" width={64} height={96} className="h-24 w-16 shrink-0 rounded-md" />
          ) : (
            <div className="h-24 w-16 shrink-0 rounded-md bg-[#d8d8de]" />
          )}
          <div className="min-w-0 space-y-2">
            <div>
              <p className="font-semibold">{title.year ? `${title.title} (${title.year})` : title.title}</p>
              {title.genres && <p className="text-sm text-[#55555c]">{title.genres}</p>}
            </div>
            <p className="text-[15px] leading-6 text-[#55555c]">{title.reason}</p>
            <div className="flex flex-wrap items-center gap-x-3.5 gap-y-2 text-[15px]">
              <span className={cn("rounded-lg px-4 py-2 font-semibold", dark ? "bg-[#2b2b31] text-white" : "bg-[#f5b722]")}>
                {button}
              </span>
              <span className="text-[#55555c] underline">{more}</span>
            </div>
          </div>
        </li>
      ))}
    </ul>
  );
}

/** One person's email, as `email/message.py` lays it out. */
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
    <div className="space-y-4 break-words rounded-xl bg-white p-5 text-[#1a1a1e] sm:p-7">
      <div className="space-y-1 border-b border-[#e2e2e6] pb-3">
        <p className="font-semibold">{preview.subject}</p>
        <p className="text-sm text-[#55555c]">
          From {sender}
          {address && ` <${address}>`}
        </p>
      </div>
      <p className="text-xl font-semibold">{preview.heading}</p>
      {preview.note && <Paragraphs text={preview.note} />}
      <Paragraphs text={preview.intro} className="text-[#55555c]" />
      {preview.ready.length > 0 && (
        <div className="space-y-2">
          {preview.ready_heading && <p className="text-lg font-semibold">{preview.ready_heading}</p>}
          {preview.ready_text && <Paragraphs text={preview.ready_text} className="text-[#55555c]" />}
          <Titles titles={preview.ready} button={preview.watch_button} more={preview.more} />
        </div>
      )}
      {preview.titles.length > 0 && (
        <div className={cn("space-y-2", preview.ask_heading && "rounded-xl bg-[#f4f4f6] px-5 pt-5")}>
          {preview.ask_heading && <p className="text-lg font-semibold">{preview.ask_heading}</p>}
          {preview.ask_text && <Paragraphs text={preview.ask_text} className="text-[#55555c]" />}
          <Titles
            titles={preview.titles}
            button={preview.button}
            more={preview.more}
            dark={Boolean(preview.ask_heading)}
          />
        </div>
      )}
      <p className="border-t border-[#e2e2e6] pt-3 text-sm text-[#55555c]">{preview.footer}</p>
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
