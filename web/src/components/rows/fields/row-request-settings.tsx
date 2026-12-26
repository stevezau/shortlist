/**
 * A row's own Sonarr/Radarr request settings, in the row editor.
 *
 * Its own component rather than another 250 lines in `row-editor.tsx`, which is already long enough
 * that a reader has to scroll past four unrelated sections to find anything.
 *
 * Two rules shape what is offered here, and both are enforced on the server too — this UI is the
 * explanation, never the enforcement:
 *
 *  - **Ceilings are not overridable.** `max_per_run` and the rating source belong to the run and to
 *    the one MDBList account. A row may set `req_max_per_row` to take LESS of the run's cap; it can
 *    never take more, so the caption says what the run allows rather than offering to raise it.
 *  - **Only the filing choices are per row** — profile, root folder, and how much of a show Sonarr
 *    takes. URL and API key stay global: the case this serves is one Radarr filing a kids row into
 *    /data/Kids at a lower profile, not a second Radarr.
 *
 * Not rendered at all for a shared row. A shared row is built from titles people have already
 * WATCHED, which are by definition already on the server, so it can never surface a missing title to
 * request — controls here would be offered and then silently ignored.
 */
import { type ReactNode, useState } from "react";
import { Link } from "react-router";

import { ArrFilingFields } from "@/components/fields/arr-filing-fields";
import { GlobalDefaultToggle } from "@/components/rows/fields/global-default-row";
import { NumberInput } from "@/components/fields/number-input";
import { ShowSeasonsControl } from "@/components/fields/show-seasons-control";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import {
  requestAutoSendGlobal,
  requestAutoSendSeed,
  requestAutoUserTagGlobal,
  requestAutoUserTagSeed,
  requestLanguageSeed,
  requestSonarrMonitorSeed,
  requestDemandGlobal,
  requestDemandSeed,
  requestMaxPerRunGlobal,
  requestMaxPerRunSeed,
  requestLanguageGlobal,
  requestRatingGlobal,
  requestRatingSeed,
  requestRootFolderGlobal,
  requestSonarrMonitorGlobal,
  requestYearGlobal,
  requestYearSeed,
} from "@/lib/rows/row-globals";
import type { RowLanguageMode } from "@/lib/requests/request-language";
import {
  asLanguageMode,
  COMMON_LANGUAGES,
  LANGUAGE_MODE_HINTS,
  LANGUAGE_MODE_LABELS,
  LANGUAGE_MODES,
  languageName,
} from "@/lib/requests/request-language";
import type { RowSonarrMonitor } from "@/lib/requests/sonarr-monitor";
import { asSeasonCount } from "@/lib/requests/sonarr-monitor";
import type { PlexLibrary, Settings } from "@/lib/types";
import { MAX_REQUESTS_PER_RUN } from "@/lib/constants";

// The server's bounds on a row's request fields (`rows/editing.py`). Where it sets no ceiling, the
// server-wide setting's own.
const MAX_RATING = 10;
const MAX_DEMAND = 1000;
const MAX_YEAR = 2999;

/** The subset of the row draft this section reads and writes. */
export type RowRequestInput = {
  req_min_rating: number | null;
  req_min_demand: number | null;
  req_min_year: number | null;
  req_max_year: number | null;
  req_auto_send: boolean | null;
  req_auto_user_tag: boolean | null;
  req_max_per_row: number | null;
  req_radarr_root_folder: string | null;
  req_radarr_quality_profile_id: number | null;
  req_sonarr_root_folder: string | null;
  req_sonarr_quality_profile_id: number | null;
  req_sonarr_monitor: RowSonarrMonitor;
  req_season_count: number | null;
  req_language_mode: RowLanguageMode;
  req_preferred_languages: string[] | null;
  req_min_rating_other: number | null;
  req_skip_library_keys: string[] | null;
  request_tag: string;
};

/**
 * Which of the row's libraries it asks for titles for. No "same as Settings" toggle: there is no global
 * for this, so every library is simply on until the owner turns it off. Switches are for the row's own
 * libraries only; a skipped key that is no longer one of them is left in the saved value untouched.
 */
function RequestLibraries({
  libraries,
  skipped,
  target,
  onChange,
}: {
  libraries: PlexLibrary[];
  skipped: string[];
  target: "arr" | "overseerr";
  onChange: (skipped: string[] | null) => void;
}) {
  // Where a library's requests go, not its type: a library is usually named after its type, so
  // "Movies" under "Movies" said nothing.
  const asks = (library: PlexLibrary) =>
    target === "overseerr" ? "Asks Overseerr" : library.type === "movie" ? "Asks Radarr" : "Asks Sonarr";
  const off = libraries.filter((library) => skipped.includes(library.key));
  const toggle = (key: string, on: boolean) => {
    const next = on ? skipped.filter((k) => k !== key) : [...skipped, key];
    onChange(next.length > 0 ? next : null);
  };
  return (
    <div className="space-y-3 border-t pt-4 first:border-t-0 first:pt-0">
      <p className="font-medium">Which libraries get requests</p>
      <p className="text-sm text-muted-foreground">
        Turn a library off and this row stops asking for its titles.
      </p>
      <ul className="space-y-2">
        {libraries.map((library) => {
          const id = `row-req-library-${library.key}`;
          return (
            <li
              key={library.key}
              className="flex items-center justify-between gap-4"
            >
              <Label htmlFor={id} className="flex flex-col gap-0.5 font-normal">
                <span>{library.title}</span>
                <span className="text-xs text-muted-foreground">
                  {asks(library)}
                </span>
              </Label>
              <Switch
                id={id}
                checked={!skipped.includes(library.key)}
                onCheckedChange={(checked) => toggle(library.key, checked)}
              />
            </li>
          );
        })}
      </ul>
      {off.length === libraries.length ? (
        <p className="text-sm text-muted-foreground">
          With every library off, this row asks for nothing.
        </p>
      ) : off.length > 0 ? (
        <p className="text-sm text-muted-foreground">
          Titles already waiting in your inbox stay there until you send or
          dismiss them.
        </p>
      ) : null}
    </div>
  );
}

/**
 * One "leave on the global default, or override it here" field.
 *
 * Uses the same `GlobalDefaultToggle` every other inheriting field in the row editor uses
 * (`InheritableField`), so it matches the rest of the editor.
 */
function RequestField({
  label,
  labelFor,
  description,
  inheriting,
  overridden,
  globalValue,
  onToggle,
  after,
  children,
}: {
  label: string;
  labelFor?: string;
  description?: ReactNode;
  inheriting: boolean;
  /** For a field that can be open with nothing chosen: whether a value is. */
  overridden?: boolean;
  globalValue: string | null;
  onToggle: (usesGlobal: boolean) => void;
  /** Extra content shown regardless of inheriting (the one-person demand warning). */
  after?: ReactNode;
  children: ReactNode;
}) {
  return (
    <div className="space-y-3 border-t pt-4 first:border-t-0 first:pt-0">
      <GlobalDefaultToggle
        heading={
          labelFor ? (
            <Label htmlFor={labelFor} className="font-medium">
              {label}
            </Label>
          ) : (
            label
          )
        }
        name={label}
        inheriting={inheriting}
        overridden={overridden}
        globalValue={globalValue}
        onChange={onToggle}
      />
      {description && <p className="text-sm text-muted-foreground">{description}</p>}
      {!inheriting && children}
      {after}
    </div>
  );
}

/**
 * A row's own root folder and quality profile for one app, chosen from the app's lists.
 *
 * Whether the fields are open is remembered here as well as read off the values: both pickers can sit on
 * "Same as Settings" (nothing stored), and the fields must not vanish while they are being chosen.
 */
function RowFiling({
  service,
  label,
  description,
  settings,
  rootFolder,
  profileId,
  onChange,
}: {
  service: "radarr" | "sonarr";
  label: string;
  description: string;
  settings: Settings | undefined;
  rootFolder: string | null;
  profileId: number | null;
  onChange: (next: { rootFolder?: string | null; profileId?: number | null }) => void;
}) {
  const [opened, setOpened] = useState(false);
  const app = service === "radarr" ? "Radarr" : "Sonarr";
  const chosen = rootFolder !== null || profileId !== null;
  const choose = (next: { rootFolder?: string | null; profileId?: number | null }) => {
    setOpened(true);
    onChange(next);
  };
  return (
    <RequestField
      label={label}
      description={description}
      inheriting={!opened && !chosen}
      overridden={chosen}
      globalValue={requestRootFolderGlobal(settings, service)}
      onToggle={(on) => {
        setOpened(!on);
        if (on) onChange({ rootFolder: null, profileId: null });
      }}
    >
      <ArrFilingFields
        service={service}
        rootFolder={rootFolder ?? ""}
        profileId={profileId ?? 0}
        onFolderChange={(folder) => choose({ rootFolder: folder || null })}
        onProfileChange={(id) => choose({ profileId: id || null })}
        inheritLabel="Same as Settings"
        labels={{ profile: `${app} quality profile`, folder: `${app} folder` }}
      />
    </RequestField>
  );
}

export function RowRequestSettings({
  input,
  set,
  settings,
  requestsEnabled,
  target,
  radarrReady,
  sonarrReady,
  media,
  audienceSize,
  libraries,
}: {
  input: RowRequestInput;
  set: (patch: Partial<RowRequestInput>) => void;
  settings: Settings | undefined;
  /** Whether Sonarr/Radarr requests are on at all. Off means these controls cannot do anything. */
  requestsEnabled: boolean;
  /** Where requests are filed. */
  target: "arr" | "overseerr";
  /** Whether Radarr/Sonarr are set up enough for a per-row override to have any effect. */
  radarrReady: boolean;
  sonarrReady: boolean;
  /** Which library types this row draws from — hides the other app's fields on a single-media row. */
  media: "movie" | "show" | "both";
  /** How many people this row's audience holds, for the "never asks for anything" warning below. */
  audienceSize: number | null;
  /** The row's own libraries, or null while they load (or failed): the library switches then show
   *  nothing and the Radarr/Sonarr fields follow `media` alone. */
  libraries: PlexLibrary[] | null;
}) {
  // Overseerr/Seerr drives its own filing, so the fields for CHOOSING where a title lands (Radarr's
  // folder/profile, Sonarr's, and the request tag) can't do anything there.
  // A type with no library left switched on asks for nothing, so its fields could not do anything.
  const skipped = input.req_skip_library_keys ?? [];
  const enabled = libraries?.filter((library) => !skipped.includes(library.key)) ?? null;
  const noEnabledMovies = enabled !== null && !enabled.some((library) => library.type === "movie");
  const noEnabledShows = enabled !== null && !enabled.some((library) => library.type === "show");
  const hideRadarr = target === "overseerr" || !radarrReady || media === "show" || noEnabledMovies;
  const hideSonarr = target === "overseerr" || !sonarrReady || media === "movie" || noEnabledShows;
  const hideTag = target === "overseerr";
  const destination = target === "overseerr" ? "Overseerr" : "Sonarr/Radarr";
  // Both routes take a season choice; a Sonarr that isn't set up only matters when it is the route.
  const hideShowSeasons =
    media === "movie" || (target !== "overseerr" && !sonarrReady) || noEnabledShows;

  const globalMinDemand =
    typeof settings?.["requests.min_demand"] === "number"
      ? settings["requests.min_demand"]
      : null;
  const effectiveMinDemand = input.req_min_demand ?? globalMinDemand;
  const soleAudienceWarning =
    audienceSize === 1 && effectiveMinDemand !== null && effectiveMinDemand > 1;

  // Off, none of the fields below can do anything, so only the note shows. Hiding them clears
  // nothing: the row keeps what it holds for when requests are turned on.
  if (!requestsEnabled) {
    return (
      <div className="space-y-4">
        <p className="rounded-md bg-muted/60 p-3 text-sm text-muted-foreground">
          Requests are turned off, so this row won&rsquo;t ask for anything.
          Turn them on in{" "}
          <Link
            to="/settings#requests"
            className="underline underline-offset-2 hover:text-foreground"
          >
            Settings → Requests
          </Link>{" "}
          to choose what it asks for.
        </p>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {libraries && libraries.length > 0 && (
        <RequestLibraries
          libraries={libraries}
          skipped={skipped}
          target={target}
          onChange={(next) => set({ req_skip_library_keys: next })}
        />
      )}

      <RequestField
        label="How many this row may ask for"
        labelFor="row-req-max"
        description="A lower number holds this row back. It can’t take more than the run allows."
        inheriting={input.req_max_per_row === null}
        globalValue={requestMaxPerRunGlobal(settings)}
        onToggle={(on) => set({ req_max_per_row: on ? null : requestMaxPerRunSeed(settings) })}
      >
        <NumberInput
          id="row-req-max"
          min={0}
          max={MAX_REQUESTS_PER_RUN}
          value={input.req_max_per_row ?? 0}
          onCommit={(req_max_per_row) => set({ req_max_per_row })}
        />
        <p className="text-sm text-muted-foreground">
          {input.req_max_per_row === 0
            ? "This row never asks for anything on its own. Its picks still wait in Requests for you to approve."
            : `At most ${input.req_max_per_row} per run from this row.`}
        </p>
      </RequestField>

      <RequestField
        label="Approval"
        description={`Automatic sends this row's strongest picks straight to ${destination}. Otherwise they wait in Requests.`}
        inheriting={input.req_auto_send === null}
        globalValue={requestAutoSendGlobal(settings)}
        onToggle={(on) => set({ req_auto_send: on ? null : requestAutoSendSeed(settings) })}
      >
        <div className="flex items-center justify-between gap-4">
          <span className="text-sm">Send automatically</span>
          <Switch
            checked={input.req_auto_send ?? false}
            onCheckedChange={(checked) => set({ req_auto_send: checked })}
            aria-label="Ask automatically for this row"
          />
        </div>
      </RequestField>

      <RequestField
        label="Minimum rating"
        labelFor="row-req-rating"
        inheriting={input.req_min_rating === null}
        globalValue={requestRatingGlobal(settings)}
        onToggle={(on) => set({ req_min_rating: on ? null : requestRatingSeed(settings) })}
      >
        <NumberInput
          id="row-req-rating"
          min={0}
          max={MAX_RATING}
          step={0.1}
          value={input.req_min_rating ?? requestRatingSeed(settings)}
          onCommit={(req_min_rating) => set({ req_min_rating })}
        />
      </RequestField>

      <RequestField
        label="How many people must want it"
        labelFor="row-req-demand"
        description="Counted within this row only."
        inheriting={input.req_min_demand === null}
        globalValue={requestDemandGlobal(settings)}
        onToggle={(on) => set({ req_min_demand: on ? null : requestDemandSeed(settings) })}
        after={
          soleAudienceWarning ? (
            <p role="alert" className="text-sm text-destructive-text">
              Only one person gets this row, so any value above 1 means it
              never asks for anything.
            </p>
          ) : null
        }
      >
        <NumberInput
          id="row-req-demand"
          min={1}
          max={MAX_DEMAND}
          value={input.req_min_demand ?? 1}
          onCommit={(req_min_demand) => set({ req_min_demand })}
        />
      </RequestField>

      <RequestField
        label="Release years"
        description="A box left at 0 has no limit at that end."
        inheriting={input.req_min_year === null && input.req_max_year === null}
        globalValue={requestYearGlobal(settings)}
        onToggle={(on) => {
          const seed = requestYearSeed(settings);
          set(
            on
              ? { req_min_year: null, req_max_year: null }
              : { req_min_year: seed.min, req_max_year: seed.max },
          );
        }}
      >
        <div className="flex items-center gap-2">
          <NumberInput
            id="row-req-min-year"
            aria-label="Earliest release year"
            min={0}
            max={MAX_YEAR}
            value={input.req_min_year ?? 0}
            onCommit={(req_min_year) => set({ req_min_year })}
          />
          <span className="text-sm text-muted-foreground">to</span>
          <NumberInput
            id="row-req-max-year"
            aria-label="Latest release year"
            min={0}
            max={MAX_YEAR}
            value={input.req_max_year ?? 0}
            onCommit={(req_max_year) => set({ req_max_year })}
          />
        </div>
      </RequestField>

      <RequestField
        label="Language for this row"
        labelFor="row-req-language-mode"
        description="For this row only, such as English for a kids row."
        inheriting={input.req_language_mode === null}
        globalValue={requestLanguageGlobal(settings)}
        onToggle={(on) => {
          const seed = requestLanguageSeed(settings);
          set(
            on
              ? {
                  req_language_mode: null,
                  req_preferred_languages: null,
                  req_min_rating_other: null,
                }
              : { req_language_mode: seed.mode, req_preferred_languages: seed.languages },
          );
        }}
      >
        <Select
          id="row-req-language-mode"
          value={input.req_language_mode ?? "any"}
          onChange={(e) =>
            set({ req_language_mode: asLanguageMode(e.target.value) })
          }
        >
          {LANGUAGE_MODES.map((mode) => (
            <option key={mode} value={mode}>
              {LANGUAGE_MODE_LABELS[mode]}
            </option>
          ))}
        </Select>
        <p className="text-sm text-muted-foreground">
          {LANGUAGE_MODE_HINTS[input.req_language_mode ?? "any"]}
        </p>
        {input.req_language_mode !== null &&
          input.req_language_mode !== "any" && (
            <div className="flex flex-wrap items-center gap-2 pt-1">
              {(input.req_preferred_languages ?? []).map((code) => (
                <span
                  key={code}
                  className="inline-flex items-center gap-1.5 rounded-full border border-primary/40 bg-primary/5 px-3 py-1 text-sm"
                >
                  {languageName(code)}
                  <button
                    type="button"
                    aria-label={`Remove ${languageName(code)} from this row`}
                    className="text-muted-foreground hover:text-foreground"
                    onClick={() =>
                      set({
                        req_preferred_languages: (
                          input.req_preferred_languages ?? []
                        ).filter((c) => c !== code),
                      })
                    }
                  >
                    &times;
                  </button>
                </span>
              ))}
              <Select
                compact
                aria-label="Add a language to this row"
                className="text-sm"
                value=""
                onChange={(e) => {
                  const code = e.target.value;
                  if (!code) return;
                  set({
                    req_preferred_languages: [
                      ...(input.req_preferred_languages ?? []),
                      code,
                    ],
                  });
                }}
              >
                <option value="">Add a language…</option>
                {COMMON_LANGUAGES.filter(
                  (c) => !(input.req_preferred_languages ?? []).includes(c),
                ).map((c) => (
                  <option key={c} value={c}>
                    {languageName(c)} ({c})
                  </option>
                ))}
              </Select>
              {/* `[]` is a row that CLEARED its languages; `null` means it inherits the owner's
                  list and the run will use that — warning there would contradict what actually
                  happens. Only reachable via a PATCH that sets the mode without the list, but that
                  is a documented API shape. */}
              {input.req_preferred_languages !== null &&
                input.req_preferred_languages.length === 0 && (
                  <p role="alert" className="w-full text-sm text-destructive-text">
                    {input.req_language_mode === "only"
                      ? "With no languages listed, this row will never ask for anything. Add at least one."
                      : "With no languages listed, every title counts as another language and has to clear the higher bar."}
                  </p>
                )}
            </div>
          )}
      </RequestField>

      {!hideTag && (
        <div className="space-y-2 border-t pt-4">
          <Label htmlFor="row-request-tag">Request tag (optional)</Label>
          <Input
            id="row-request-tag"
            value={input.request_tag}
            onChange={(event) => set({ request_tag: event.target.value })}
            placeholder="e.g. picked-for-family"
            maxLength={64}
            className="max-w-xs"
          />
          <p className="text-sm text-muted-foreground">
            An extra tag on requests from this row.
          </p>
        </div>
      )}

      {!hideTag && (
        <RequestField
          label="Tag requests with who they're for"
          description="Tags each request with the person's name. A tag set on their user page wins."
          inheriting={input.req_auto_user_tag === null}
          globalValue={requestAutoUserTagGlobal(settings)}
          onToggle={(on) => set({ req_auto_user_tag: on ? null : requestAutoUserTagSeed(settings) })}
        >
          <div className="flex items-center justify-between gap-4">
            <span className="text-sm">Tag by person</span>
            <Switch
              checked={input.req_auto_user_tag ?? false}
              onCheckedChange={(checked) =>
                set({ req_auto_user_tag: checked })
              }
              aria-label="Tag this row's requests by person"
            />
          </div>
        </RequestField>
      )}

      {!hideRadarr && (
        <RowFiling
          service="radarr"
          label="Where films from this row land"
          description="The Radarr root folder and quality profile for films this row asks for."
          settings={settings}
          rootFolder={input.req_radarr_root_folder}
          profileId={input.req_radarr_quality_profile_id}
          onChange={({ rootFolder, profileId }) =>
            set({
              ...(rootFolder !== undefined && { req_radarr_root_folder: rootFolder }),
              ...(profileId !== undefined && { req_radarr_quality_profile_id: profileId }),
            })
          }
        />
      )}

      {!hideSonarr && (
        <RowFiling
          service="sonarr"
          label="Where shows from this row land"
          description="The Sonarr root folder and quality profile for shows this row asks for."
          settings={settings}
          rootFolder={input.req_sonarr_root_folder}
          profileId={input.req_sonarr_quality_profile_id}
          onChange={({ rootFolder, profileId }) =>
            set({
              ...(rootFolder !== undefined && { req_sonarr_root_folder: rootFolder }),
              ...(profileId !== undefined && { req_sonarr_quality_profile_id: profileId }),
            })
          }
        />
      )}
      {!hideShowSeasons && (
        <RequestField
          label="How much of a show this row grabs"
          inheriting={input.req_sonarr_monitor === null}
          globalValue={requestSonarrMonitorGlobal(settings)}
          onToggle={(on) => {
            const seed = requestSonarrMonitorSeed(settings);
            set(
              on
                ? { req_sonarr_monitor: null, req_season_count: null }
                : { req_sonarr_monitor: seed.mode, req_season_count: seed.count },
            );
          }}
        >
          <ShowSeasonsControl
            mode={input.req_sonarr_monitor ?? "all"}
            // A row saved before the count existed carries none, and the run then uses the global's.
            count={
              input.req_season_count ??
              asSeasonCount(settings?.["requests.season_count"])
            }
            target={target}
            onChange={({ mode, count }) =>
              set({ req_sonarr_monitor: mode, req_season_count: count })
            }
          />
        </RequestField>
      )}
    </div>
  );
}
