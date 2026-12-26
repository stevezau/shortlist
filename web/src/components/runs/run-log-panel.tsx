import { Download } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { Segmented } from "@/components/fields/segmented";
import { Select } from "@/components/ui/select";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { apiUrl } from "@/lib/api";
import { plural } from "@/lib/format";
import {
  describeCounts,
  isServerStage,
  LOG_FILTERS,
  matchesLogFilter,
  STAGE_LABELS,
  type LogFilter,
} from "@/lib/runs/run-stages";
import type { RunLogEntry } from "@/lib/types";
import { cn } from "@/lib/utils";
import { clockTime } from "@/lib/when";

function LogLine({ entry, name }: { entry: RunLogEntry; name: string }) {
  const time = entry.ts ? clockTime(entry.ts) : "";
  const label = STAGE_LABELS[entry.stage] ?? entry.stage;
  const detail = describeCounts(entry.counts ?? {});
  // A line the run logged at a level carries no person either, so its subject column is empty too.
  const server = isServerStage(entry.user) || !entry.user;

  return (
    <div className="flex flex-wrap gap-x-2 gap-y-0.5 py-1 sm:flex-nowrap sm:py-px">
      {time && (
        <span className="w-20 shrink-0 tabular-nums text-muted-foreground">
          {time}
        </span>
      )}
      {/* A server-wide phase has no person: the column stays, empty, so the messages line up. */}
      <span
        aria-hidden={server || undefined}
        className={cn("max-w-32 shrink-0 truncate font-medium sm:w-32", server && "hidden sm:block")}
      >
        {server ? "" : name}
      </span>
      <span
        className={cn(
          "min-w-0 flex-1 basis-40 break-words",
          entry.stage === "error"
            ? "text-destructive-text"
            : entry.level === "warning"
              ? "text-warning"
              : "text-muted-foreground",
        )}
      >
        {label}
        {detail ? ` · ${detail}` : ""}
        {entry.reason ? `: ${entry.reason}` : ""}
      </span>
    </div>
  );
}

/**
 * A run's full activity log: filterable, searchable, downloadable, and pinned to the tail while live.
 *
 * It is the one thing you need while a run is in flight, so it gets room and sits where it can be
 * reached without scrolling past everything else.
 */
export function RunLogPanel({
  runId,
  entries,
  running,
  people,
  names,
}: {
  runId: number;
  entries: RunLogEntry[];
  running: boolean;
  /** The run's people, for the person filter and the Per-person view. */
  people: string[];
  /** Slug to the name the owner knows them by. A subject it lacks (a shared row) prints as sent. */
  names?: ReadonlyMap<string, string>;
}) {
  const [filter, setFilter] = useState<LogFilter>("all");
  const [person, setPerson] = useState("");
  const [search, setSearch] = useState("");
  // "Follow", named and behaved exactly as on the main Logs page — same control, same wording, so
  // the two log views are not two different ideas of the same thing.
  const [follow, setFollow] = useState(true);
  const boxRef = useRef<HTMLDivElement>(null);
  const nameOf = useCallback((slug: string) => names?.get(slug) ?? slug, [names]);
  const options = [...people].sort((a, b) => nameOf(a).localeCompare(nameOf(b)));

  const visible = useMemo(() => {
    const roster = new Set(people);
    const needle = search.trim().toLowerCase();
    return entries.filter((entry) => {
      if (!matchesLogFilter(filter, entry.stage, entry.user, roster)) return false;
      if (person && entry.user !== person) return false;
      if (!needle) return true;
      const label = STAGE_LABELS[entry.stage] ?? entry.stage;
      return `${nameOf(entry.user)} ${label} ${entry.reason ?? ""}`
        .toLowerCase()
        .includes(needle);
    });
  }, [entries, filter, person, search, people, nameOf]);

  useEffect(() => {
    if (!follow) return;
    const box = boxRef.current;
    if (!box) return;
    // Scroll the BOX, never the page: scrollIntoView here walks up and drags the whole page to the
    // bottom every time a person completes.
    //
    // `scrollTo` falls back to assigning scrollTop, because jsdom does not implement it on elements:
    // calling it unguarded threw and took the entire log panel down with it.
    //
    // An instant jump, never `smooth`: a smooth scroll fires scroll events on its way down, and the
    // handler below read the first of them as the reader scrolling up and switched Follow off the
    // moment the tab opened. The Logs page jumps the same way.
    if (typeof box.scrollTo === "function") {
      box.scrollTo({ top: box.scrollHeight, behavior: "auto" });
    } else {
      box.scrollTop = box.scrollHeight;
    }
  }, [visible.length, follow]);

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <Segmented
          value={filter}
          options={LOG_FILTERS}
          onChange={setFilter}
          ariaLabel="Filter the activity log"
        />
        {people.length > 1 && (
          <Select
            value={person}
            onChange={(event) => setPerson(event.target.value)}
            aria-label="Filter by person"
            compact className="text-sm"
          >
            <option value="">Everyone</option>
            {options.map((slug) => (
              <option key={slug} value={slug}>
                {nameOf(slug)}
              </option>
            ))}
          </Select>
        )}
        <Input
          value={search}
          onChange={(event) => setSearch(event.target.value)}
          placeholder="Filter…"
          aria-label="Search the activity log"
          className="h-8 w-40"
        />
        <div className="ml-auto flex items-center gap-3">
          <label className="flex cursor-pointer items-center gap-2 text-sm text-muted-foreground">
            <Switch
              checked={follow}
              onCheckedChange={setFollow}
              aria-label="Follow new log lines"
            />
            Follow
          </label>
          {!follow && (
            <Button variant="outline" size="sm" onClick={() => setFollow(true)}>
              Jump to latest
            </Button>
          )}
          <Button asChild variant="ghost" size="sm">
            <a href={apiUrl(`/api/runs/${runId}/log?format=text`)} download>
              <Download className="h-3.5 w-3.5" aria-hidden />
              Download
            </a>
          </Button>
        </div>
      </div>

      <div
        ref={boxRef}
        // Tall enough to be the page's main content rather than a footnote, and scrolling in its
        // own box so the page body never scrolls sideways or jumps.
        className="h-[60vh] min-h-64 overflow-auto rounded-md bg-muted/40 p-3 font-mono text-xs"
        role="log"
        aria-live={follow ? "polite" : "off"}
        aria-label="Run activity log"
        onScroll={(event) => {
          const box = event.currentTarget;
          const nearBottom =
            box.scrollHeight - box.scrollTop - box.clientHeight < 40;
          if (!nearBottom && follow) setFollow(false);
        }}
      >
        {visible.length === 0 ? (
          <p className="text-muted-foreground">
            {entries.length > 0 ? (
              "Nothing matches those filters."
            ) : running ? (
              "Starting…"
            ) : (
              <>
                No activity recorded for this run.
                {/* Say WHY. A run from before activity logs were stored has an empty tab through no
                    fault of its own, and "no activity" on a run that plainly did work reads as a
                    broken feature rather than as missing history. */}
                <span className="block text-muted-foreground/70">
                  Older runs have no stored log.
                </span>
              </>
            )}
          </p>
        ) : (
          visible.map((entry) => (
            <LogLine key={entry.seq} entry={entry} name={nameOf(entry.user)} />
          ))
        )}
      </div>

      <p className="text-xs text-muted-foreground">
        {visible.length === entries.length
          ? plural(entries.length, "line")
          : `${visible.length} of ${entries.length} lines`}
      </p>
    </div>
  );
}
