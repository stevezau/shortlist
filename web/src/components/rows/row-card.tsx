import { useState } from "react";

import {
  Image as ImageIcon,
  ListChecks,
  Pencil,
  TextCursorInput,
  Trash2,
} from "lucide-react";
import { Link } from "react-router";

import { OverflowMenu } from "@/components/rows/overflow-menu";
import { builtAt, mediaLabel, rowReach, savedTheme } from "@/components/rows/row-facts";
import { RowRunAction } from "@/components/rows/row-run-action";
import { RowEnableToggle } from "@/components/rows/row-enable-toggle";
import { ReadableRowName } from "@/components/rows/readable-row-name";
import { PosterWords } from "@/components/rows/poster-words";
import { Badge } from "@/components/ui/badge";
import { TitlePoster } from "@/components/title-poster";
import { api } from "@/lib/api";
import { useAgentStatus } from "@/lib/rows/agent";
import { audienceSummary, NOBODY, rowProblems, themedName } from "@/lib/rows/collections";
import { DEFAULT_ROW_SLUG } from "@/lib/constants";
import { describeCron } from "@/lib/cron";
import { posterImageVersion } from "@/lib/poster-version";
import { renderRowName, sampleLibraryName, settingNumber } from "@/lib/format";
import { seasonStatusLine } from "@/lib/seasons/seasons";
import { useLibraries, useSettings } from "@/lib/queries";
import type { Collection, PlexLibrary, User } from "@/lib/types";
import { cn } from "@/lib/utils";

/**
 * The row's configured poster when it can be rendered locally or is already cached, otherwise four
 * latest picks, then a neutral tile. Seeing the configured poster here must never create artwork.
 *
 * The slot is the same size whichever it shows, so every name in the list starts at the same x. The
 * picks are `preview_titles`, from the row's most recent delivery; fewer than four would leave holes
 * in the grid, so they are the useful fallback when no configured poster is available.
 */
function RowCollage({ collection, libraries = [] }: { collection: Collection; libraries?: PlexLibrary[] }) {
  const slot = "h-16 w-11 shrink-0 overflow-hidden rounded border sm:h-20 sm:w-14";
  const picks = collection.preview_titles;
  const poster = collection.poster;
  const version = poster
    ? [poster.mode, poster.title, poster.subtitle, poster.style, posterImageVersion(poster)].join("|")
    : "";
  const [imageFailedFor, setImageFailedFor] = useState<string | null>(null);
  const libraryName = representativeLibraryName(collection, libraries);
  const season = collection.season_status?.showing ?? collection.season_status?.next ?? undefined;
  const theme = savedTheme(collection);

  if (poster?.mode === "text") {
    const rowName = renderRowName(
      collection.name_template || collection.name,
      "Fargo",
      "Sarah",
      libraryName,
      season,
      theme,
    );
    const title = renderRowName(poster.title, "Fargo", "Sarah", libraryName, season, theme);
    const subtitle = renderRowName(poster.subtitle, "Fargo", "Sarah", libraryName, season, theme);
    return (
      <div aria-hidden="true" className={slot}>
        <PosterWords
          title={title || rowName || "Picked for You"}
          subtitle={subtitle}
        />
      </div>
    );
  }
  if (poster?.has_image && imageFailedFor !== version) {
    return (
      <img
        // The API only serves existing upload/AI bytes here. It never triggers image generation.
        src={api.posterImageUrl(collection.id, version)}
        alt=""
        aria-hidden="true"
        className={cn(slot, "object-cover")}
        onError={() => setImageFailedFor(version)}
      />
    );
  }
  if (picks.length >= 4) {
    return (
      <div aria-hidden="true" className={cn(slot, "grid grid-cols-2 grid-rows-2 gap-px bg-border")}>
        {picks.slice(0, 4).map((pick) => (
          <TitlePoster key={pick.rating_key} ratingKey={pick.rating_key} className="size-full rounded-none border-0 sm:size-full" />
        ))}
      </div>
    );
  }
  return (
    <div
      aria-hidden="true"
      title="No poster (Plex default)"
      className={cn(slot, "flex items-center justify-center border-dashed bg-muted/40")}
    >
      <ImageIcon className="size-4 text-muted-foreground/60" />
    </div>
  );
}

/** One card cannot promise a different poster for every library, so use its configured library first. */
function representativeLibraryName(
  collection: Collection,
  libraries: PlexLibrary[],
): string {
  const configured = libraries.find((library) => collection.library_keys.includes(library.key));
  const compatible = libraries.find((library) => collection.media === "both" || library.type === collection.media);
  return configured?.title ?? compatible?.title ?? sampleLibraryName(collection.media);
}

/** When the row runs, in words; a row with no schedule only runs when someone presses Run now. */
function scheduleWords(schedule: string | null): string {
  if (!schedule?.trim()) return "Manual runs only";
  return describeCron(schedule) || "Custom schedule";
}

/** "Ends Mon 06:00", with the date once a weekday alone could mean a later week. */
function endsWords(iso: string, now: Date = new Date()): string {
  const end = new Date(iso);
  const far = end.getTime() - now.getTime() > 6 * 24 * 60 * 60 * 1000;
  const day = end.toLocaleDateString("en-GB", { weekday: "short", ...(far && { day: "numeric", month: "short" }) });
  return `Ends ${day.replace(",", "")} ${end.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" })}`;
}

/** When the row last built, or what stands in for it when it isn't on Plex. */
function builtWords(collection: Collection): string {
  if (!collection.enabled) return "Off, not on Plex";
  if (collection.last_delivered_at && !collection.on_plex) return "Not on Plex until it next builds";
  if (collection.last_delivered_at) return `Built ${builtAt(collection.last_delivered_at)}`;
  // An agent row with no list has a next step; a shared one that has a theme already has its list.
  return collection.theme_mode === "agent" && !collection.theme_name
    ? "No list yet. Run now makes the first one."
    : "Not built yet";
}

/** Who gets the row. A shared row is one collection for all of them, which is the only time that is said. */
function audienceWords(collection: Collection, users: User[]): string {
  const who = audienceSummary(collection, users);
  if (collection.build !== "shared" || who === NOBODY) return who;
  return collection.audience === "everyone" ? "One row for everyone" : `One shared row for ${who}`;
}

/**
 * One line in the Rows list: what the row is, who it reaches, when it runs and last built, and the
 * things done to a row most often (switch it, run it). Everything else is in the "⋯" menu.
 *
 * A healthy row says nothing about itself. What stops it working or showing is said in words.
 *
 * The menu holds the way out too: the editor's Danger zone is where the difference between removing
 * and deleting is written down, so the menu item goes there rather than acting itself.
 */
export function RowCard({
  collection,
  users,
  onEdit,
}: {
  collection: Collection;
  users: User[];
  onEdit: () => void;
}) {
  const settings = useSettings();
  const libraries = useLibraries();
  const isDefault = collection.slug === DEFAULT_ROW_SLUG;
  const agentStatus = useAgentStatus(collection.theme_mode === "agent");
  const problems = rowProblems(
    collection,
    libraries.isSuccess ? libraries.data : null,
    settings.data,
    // Not known yet is not a problem to report.
    agentStatus.data ?? { plan_ready: true, plan_scheduled: true },
  );
  // Settings that failed to load must not read as "nothing needs setting up".
  if (settings.isError && collection.candidate_sources.length > 0) {
    problems.push("Couldn’t check where its picks come from");
  }
  if (collection.enabled && rowReach(collection, users) === 0) problems.push("No one gets it");
  const season = (collection.seasons ?? []).length > 0 ? seasonStatusLine(collection.season_status) : "";
  const hiddenToday = (collection.show_days ?? []).length > 0 && !collection.shown_today;

  // The default row's size is delivered from Settings → Defaults, not its own column (which the
  // backend ignores). Show the effective value so the line can't advertise a size no user gets.
  const effectiveSize = isDefault ? settingNumber(settings.data ?? {}, "row.size", collection.size) : collection.size;
  const built = builtWords(collection);
  const ends = collection.movie_night && collection.ends_at ? endsWords(collection.ends_at) : null;
  const when = ends ?? scheduleWords(collection.schedule);
  // Off and never built are said on narrow screens too, where the column that holds them is hidden.
  const notOnPlex = !collection.enabled || !collection.on_plex;

  return (
    <li
      className={cn(
        "grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 gap-y-1 p-3 min-[360px]:grid-cols-[auto_minmax(0,1fr)_auto]",
        "sm:gap-x-4 sm:p-4 xl:grid-cols-[auto_minmax(0,1fr)_14rem_12rem_auto]",
      )}
    >
      <div className={cn("row-span-2 hidden min-[360px]:block", !collection.enabled && "opacity-50")}>
        <RowCollage collection={collection} libraries={libraries.isSuccess ? libraries.data : []} />
      </div>
      <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 self-end">
        <h2 className="min-w-0 max-w-full text-base font-medium [overflow-wrap:anywhere]">
          <Link
            to={`/rows/${collection.id}`}
            className="rounded-sm hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            <ReadableRowName row={collection} libraries={libraries.data} className="" />
          </Link>
        </h2>
        {collection.theme_mode === "agent" ? (
          <Badge>AI row</Badge>
        ) : (
          collection.theme_id !== null && collection.theme_id !== undefined && <Badge>AI</Badge>
        )}
      </div>
      {/* With an error under a control, the group takes a line of its own so the message has room. */}
      <div
        className={cn(
          "col-start-2 row-start-1 flex flex-wrap items-center justify-end gap-1 sm:gap-2",
          "min-[360px]:col-start-3 xl:col-start-5 xl:row-span-2",
          "has-[[role=alert]]:col-span-full has-[[role=alert]]:col-start-1 has-[[role=alert]]:row-start-3",
        )}
      >
        <RowEnableToggle collection={collection} />
        <RowRunAction collection={collection} compact />
        <OverflowMenu
          label={`More actions for ${themedName(collection, collection.name)}`}
          items={[
            { label: "Edit", icon: Pencil, onSelect: onEdit },
            { label: "Runs", icon: ListChecks, to: `/runs?row=${encodeURIComponent(collection.slug)}` },
            // No state: the rename screen asks for the new name itself when nobody typed one.
            { label: "Rename on Plex…", icon: TextCursorInput, to: `/rows/${collection.id}/rename` },
            {
              label: "Remove or delete…",
              icon: Trash2,
              to: `/rows/${collection.id}#remove-this-row`,
              danger: true,
              separated: true,
            },
          ]}
        />
      </div>
      <div className="col-span-full row-start-2 min-w-0 self-start text-sm min-[360px]:col-span-2 min-[360px]:col-start-2 xl:col-span-1 xl:col-start-2">
        <p className="text-muted-foreground">
          {`${audienceWords(collection, users)}, ${effectiveSize} titles, ${mediaLabel(collection.media)}`}
        </p>
        {problems.map((problem) => (
          <p key={problem} className="text-warning">
            {problem}
          </p>
        ))}
        {/* A seasonal or day-scheduled row that is absent from Plex is otherwise indistinguishable from
            a broken one. The server resolves both, on the clock Plex follows. */}
        {season && <p className={collection.season_status?.showing ? "text-muted-foreground" : undefined}>{season}</p>}
        {hiddenToday && <p>Hidden today</p>}
        {notOnPlex && <p className="text-muted-foreground xl:hidden">{built}</p>}
        {(ends !== null || !collection.schedule?.trim()) && <p className="text-muted-foreground xl:hidden">{when}</p>}
      </div>
      <p className="col-start-3 row-span-2 row-start-1 hidden text-sm text-muted-foreground xl:block">
        {when}
      </p>
      <p className="col-start-4 row-span-2 row-start-1 hidden text-sm tabular-nums text-muted-foreground xl:block">
        {built}
      </p>
    </li>
  );
}
