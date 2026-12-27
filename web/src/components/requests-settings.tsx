import { Film, Inbox, Tv } from "lucide-react";
import { type ReactNode, useId } from "react";
import { useLocation, useNavigate } from "react-router";

import { ArrFilingFields } from "@/components/fields/arr-filing-fields";
import { NumberPresets } from "@/components/fields/number-presets";
import { RequestHoldsField } from "@/components/fields/request-holds-field";
import { SaveStatus } from "@/components/save-status";
import { Segmented } from "@/components/fields/segmented";
import { ShowSeasonsControl } from "@/components/fields/show-seasons-control";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import type { RatingSource } from "@/lib/requests/rating-sources";
import { RATING_LABELS, RATING_SOURCES } from "@/lib/requests/rating-sources";
import {
  COMMON_LANGUAGES,
  DEFAULT_DISPLAY_LANGUAGE,
  DISPLAY_LANGUAGES,
  LANGUAGE_MODE_HINTS,
  LANGUAGE_MODE_LABELS,
  LANGUAGE_MODES,
  OTHER_LANGUAGE_BAR_GAP,
  asLanguageMode,
  displayLanguageLabel,
  languageName,
  otherLanguageBar,
  type LanguageMode,
} from "@/lib/requests/request-language";
import { readLanguages, readOptionalNumber, requestReadiness } from "@/lib/requests/requests";
import { NumberInput } from "@/components/fields/number-input";
import { useSaveBarReport } from "@/components/settings/save-bar-context";
import { useSettingsForm } from "@/lib/autosave";
import { settingBool, settingNumber, settingString } from "@/lib/format";
import { readHolds, writeHolds, type HoldDraft, type HoldMedia } from "@/lib/requests/request-holds";
import { useSeerrOptions } from "@/lib/queries";
import {
  autoSendBarsMatchGuardrails,
  describeRequestFlow,
} from "@/lib/requests/request-flow";
import { selectedClass } from "@/lib/selected";
import type { SonarrMonitor } from "@/lib/requests/sonarr-monitor";
import { asSeasonCount, asSonarrMonitor } from "@/lib/requests/sonarr-monitor";
import { hasMdblist } from "@/lib/rows/sources";
import type { Settings } from "@/lib/types";
import { cn } from "@/lib/utils";

const MAX_PER_RUN = [3, 5, 10];
const MAX_PER_RUN_LABEL = "Most to send automatically in one run";

// The server's bounds (`settings/validation.py`). One value out of range refuses the whole save, so no
// box hands the form one.
const MAX_PER_RUN_LIMIT = 100;
const MAX_RATING = 10;
const MAX_DEMAND = 1000;
const MAX_VOTES = 1_000_000;
const MAX_YEAR = 2999;

type ArrForm = {
  qualityProfileId: number;
  rootFolder: string;
};

/** Where a request is filed. "arr" posts to Radarr/Sonarr; "overseerr" hands the title to
 *  Overseerr/Jellyseerr and lets IT drive them. Exclusive — never both. */
type RequestTarget = "arr" | "overseerr";

/** Every editable requests setting in one object, so the panel updates it with a single patcher. */
interface RequestsForm {
  enabled: boolean;
  target: RequestTarget;
  /** Which Overseerr account requests go out as. 0 = the API key's own (usually auto-approving). */
  overseerrUserId: number;
  radarr: ArrForm;
  sonarr: ArrForm;
  /** How much of a show a request takes: Sonarr's Add Series "Monitor" choice, or a season list for Overseerr. */
  sonarrMonitor: SonarrMonitor;
  /** How many seasons first/last take; ignored by every other mode. */
  seasonCount: number;
  ratingSource: RatingSource;
  /** How the gate treats a title's original language. "any" is the shipped default. */
  languageMode: LanguageMode;
  preferredLanguages: string[];
  /** null = follow `minRating` + 1.5. Not 0 — 0 is a real bar that nothing can fail. */
  minRatingOther: number | null;
  minRating: number;
  minVotes: number;
  minDemand: number;
  minYear: number;
  maxYear: number;
  watchlistMode: WatchlistMode;
  watchlistWeekly: number;
  maxPerRun: number;
  autoSend: boolean;
  movieHolds: HoldDraft;
  showHolds: HoldDraft;
  autoMinDemand: number;
  autoMinRating: number;
  tag: string;
  autoUserTag: boolean;
  displayLanguage: string;
}

/** A rating exception above the top of the scale is held to it. 0 or less is left as typed: the box says
 *  it needs a rating above 0, and `writeSavableHolds` keeps it out of the save meanwhile. */
function capExceptionRating(draft: HoldDraft): HoldDraft {
  return draft.minRating !== null && draft.minRating > MAX_RATING ? { ...draft, minRating: MAX_RATING } : draft;
}

/** One panel's picks as settings, without a rating exception the server would refuse. */
function writeSavableHolds(draft: HoldDraft, media: HoldMedia): Settings {
  const values = writeHolds(draft, media);
  if (draft.minRating !== null && draft.minRating <= 0) {
    return Object.fromEntries(Object.entries(values).filter(([key]) => !key.endsWith("except_min_rating")));
  }
  return values;
}

function readArr(settings: Settings, prefix: string): ArrForm {
  // The connection (address + key) lives in Settings → Connections now; this form only owns the
  // request-filing choices (quality profile + folder) for each app.
  return {
    qualityProfileId: settingNumber(
      settings,
      `${prefix}.quality_profile_id`,
      0,
    ),
    rootFolder: settingString(settings, `${prefix}.root_folder`),
  };
}

function readForm(settings: Settings): RequestsForm {
  return {
    enabled: settingBool(settings, "requests.enabled"),
    target: requestReadiness(settings).target,
    overseerrUserId: settingNumber(
      settings,
      "requests.overseerr.request_as_user_id",
      0,
    ),
    radarr: readArr(settings, "requests.radarr"),
    sonarr: readArr(settings, "requests.sonarr"),
    sonarrMonitor: asSonarrMonitor(settings["requests.sonarr.monitor"]),
    seasonCount: asSeasonCount(settings["requests.season_count"]),
    ratingSource: RATING_SOURCES.includes(
      settingString(settings, "requests.rating_source", "tmdb") as RatingSource,
    )
      ? (settingString(
          settings,
          "requests.rating_source",
          "tmdb",
        ) as RatingSource)
      : "tmdb",
    languageMode: asLanguageMode(settings["requests.language_mode"]),
    preferredLanguages: readLanguages(settings["requests.preferred_languages"]),
    // Read WITHOUT a `??` fallback to a number: null is a MEANING here ("follow the minimum
    // rating"), so defaulting it to one would show the owner a bar they never chose.
    minRatingOther: readOptionalNumber(settings["requests.min_rating_other"]),
    minRating: settingNumber(settings, "requests.min_rating", 7),
    minVotes: settingNumber(settings, "requests.min_votes", 100),
    minDemand: settingNumber(settings, "requests.min_demand", 1),
    minYear: settingNumber(settings, "requests.min_year", 0),
    maxYear: settingNumber(settings, "requests.max_year", 0),
    maxPerRun: settingNumber(settings, "requests.max_per_run", 5),
    watchlistMode: asWatchlistMode(settings["requests.watchlist_mode"]),
    watchlistWeekly: settingNumber(settings, "requests.watchlist_weekly", 5),
    autoSend: settingBool(settings, "requests.auto_send", true),
    movieHolds: readHolds(settings, "movie"),
    showHolds: readHolds(settings, "show"),
    autoMinDemand: settingNumber(settings, "requests.auto_min_demand", 3),
    autoMinRating: settingNumber(settings, "requests.auto_min_rating", 8),
    tag: settingString(settings, "requests.tag", "shortlist"),
    autoUserTag: settingBool(settings, "requests.auto_user_tag"),
    displayLanguage: settingString(settings, "requests.display_language", DEFAULT_DISPLAY_LANGUAGE),
  };
}

type WatchlistMode = "off" | "wait" | "send_suggested" | "send_all";

const WATCHLIST_MODES: { value: WatchlistMode; label: string }[] = [
  { value: "off", label: "Off" },
  { value: "wait", label: "Wait for my approval" },
  { value: "send_suggested", label: "Send the ones Shortlist showed them" },
  { value: "send_all", label: "Send them all" },
];
/** The server's ceiling (`MAX_WATCHLIST_WEEKLY`). */
const MAX_WATCHLIST_WEEKLY = 50;

const asWatchlistMode = (value: unknown): WatchlistMode =>
  WATCHLIST_MODES.find((mode) => mode.value === value)?.value ?? "off";

/** One app's where-to-file choices for requests (Radarr for movies, Sonarr for shows). The
 *  connection itself — address + API key — lives in Settings → Connections; this only picks the
 *  quality profile, folder and (Sonarr) how much of a show to take, and only once that app is
 *  connected. */
function ArrCard({
  service,
  title,
  icon,
  form,
  onChange,
  connected,
  onGoToConnections,
}: {
  service: "radarr" | "sonarr";
  title: string;
  icon: ReactNode;
  form: ArrForm;
  onChange: (next: ArrForm) => void;
  /** True once this app's URL + key are SAVED (in Connections), so its profiles/folders can load. */
  connected: boolean;
  onGoToConnections: () => void;
}) {
  return (
    <div className="space-y-4">
      <p className="flex items-center gap-2 font-medium">
        <span className="text-muted-foreground [&>svg]:h-4 [&>svg]:w-4">{icon}</span>
        {title}
      </p>

      {/* Profiles and folders come from the app itself once it's connected — no hunting for ids. */}
      {!connected ? (
        <div className="space-y-2">
          <p className="text-sm text-muted-foreground">
            {title} isn&rsquo;t connected yet. Add its address and API key on
            the {title} card in{" "}
            <strong className="font-medium text-foreground">
              Connections
            </strong>
            , then come back and choose how good a copy to grab and which
            folder to save it in.
          </p>
          <Button variant="outline" size="sm" onClick={onGoToConnections}>
            Go to Connections
          </Button>
        </div>
      ) : (
        <ArrFilingFields
          service={service}
          profileId={form.qualityProfileId}
          rootFolder={form.rootFolder}
          onProfileChange={(qualityProfileId) => onChange({ ...form, qualityProfileId })}
          onFolderChange={(rootFolder) => onChange({ ...form, rootFolder })}
        />
      )}
    </div>
  );
}

/** What picking this account will DO, in the dropdown itself.
 *
 *  The difference between "filed for you to look at" and "already downloading" is the single most
 *  consequential thing on this screen, and it is a property of the ACCOUNT, not of anything Shortlist
 *  sends. Leaving it to be discovered from where the titles ended up is how someone finds out the
 *  hard way. Partial is real and worth naming: an account can auto-approve films but not shows. */
function accountEffect(u: {
  auto_approve_movies?: boolean;
  auto_approve_tv?: boolean;
}): string {
  const films = u.auto_approve_movies ?? false;
  const shows = u.auto_approve_tv ?? false;
  if (films && shows) return "approves automatically";
  if (!films && !shows) return "requests wait for approval";
  return films
    ? "films approve automatically, shows wait"
    : "shows approve automatically, films wait";
}

/** Where requests go when Overseerr/Jellyseerr is the target. Deliberately much smaller than
 *  `ArrCard`: quality profile, root folder and 4K routing are the *seerr's own rules, which is the
 *  whole reason to route through it. The only choice left is whose name the request goes out under. */
function OverseerrCard({
  userId,
  onUserChange,
  connected,
  onGoToConnections,
}: {
  userId: number;
  onUserChange: (next: number) => void;
  connected: boolean;
  onGoToConnections: () => void;
}) {
  const options = useSeerrOptions(connected);
  const userSelectId = useId();
  // Undefined while the list is still loading as well as when it genuinely lacks the account —
  // both mean "cannot name it yet", which is exactly when the fallback option below is needed.
  const defaultAccount = options.data?.users.find(
    (u) => u.id === options.data?.default_user_id,
  );
  // Resolve 0 ("Server default") to the account the API key actually is, the same way the panel
  // does. Looking up the raw 0 finds nothing, so everything keyed on `chosen` silently vanished on
  // the one setting almost everybody leaves alone.
  const chosen =
    options.data?.users.find(
      (u) => u.id === (userId || options.data?.default_user_id),
    ) ?? undefined;
  const others = (options.data?.users ?? []).filter(
    (u) => u.id !== options.data?.default_user_id,
  );
  const serviceAccounts = others.filter((u) => !u.is_plex_user);
  const people = others.filter((u) => u.is_plex_user);
  // An account already able to hold requests for review, if there is one.
  const holdingAccount = serviceAccounts.find(
    (u) => !u.auto_approve_movies && !u.auto_approve_tv,
  );

  return (
    <div className="space-y-4 border-t pt-5">
      <div className="space-y-1">
        <p className="flex items-center gap-2 font-medium">
          <Inbox aria-hidden="true" className="h-4 w-4 text-muted-foreground" />
          Overseerr / Jellyseerr
        </p>
        <p className="text-sm text-muted-foreground">
          Files a request for films and shows. It decides the quality, folder
          and approval. Overseerr, Jellyseerr and Seerr all work.
        </p>
      </div>

      {!connected ? (
        <div className="space-y-2">
          <p className="text-sm text-muted-foreground">
            Overseerr isn&rsquo;t connected yet. Add its address and API key
            on the Overseerr card in{" "}
            <strong className="font-medium text-foreground">
              Connections
            </strong>
            , then come back and choose who requests go out as.
          </p>
          <Button variant="outline" size="sm" onClick={onGoToConnections}>
            Go to Connections
          </Button>
        </div>
      ) : (
        <div className="space-y-2">
          {/* Label and control on one line. A single short choice in a full-width box reads as an
              empty text field waiting to be typed into — the two Arr cards get away with w-full
              because they sit two-up in a grid, and this one does not. Stacks under `sm`. */}
          <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
            <Label htmlFor={userSelectId} className="shrink-0">
              Request as
            </Label>
            {/* The error is shown ABOVE the control, never instead of it. An unreachable Overseerr
              cannot name its accounts, but the choice already saved is still the owner's to see
              and to undo — hiding the select left someone whose instance was briefly down unable
              to put it back to Server default. */}
            {options.isError && (
              <p className="text-sm text-destructive-text">
                Couldn&rsquo;t reach Overseerr to load its accounts. Check its
                address and API key on the Overseerr card in Connections, and
                press Test there. You can still change this back to the server
                default in the meantime.
              </p>
            )}
            <Select
              id={userSelectId}
              className="sm:w-auto sm:min-w-[24rem]"
              disabled={options.isPending}
              value={userId}
              onChange={(e) => onUserChange(Number(e.target.value))}
            >
              {/* The default carries its effect too, and it is the one that matters most — it is
                what nearly everyone will leave selected. `default_user_id` is what makes it
                nameable at all; without it this said "whoever owns the API key", which is a
                shrug where the consequence should be. */}
              <option value={0}>
                {options.isPending
                  ? "Loading…"
                  : defaultAccount
                    ? `Server default (${defaultAccount.name}): ${accountEffect(defaultAccount)}`
                    : "Server default (whoever owns the API key)"}
              </option>
              {/* Accounts made for this first, then real people. People ARE offered: on most
                  instances every account that does not auto-approve belongs to one, so hiding
                  them left owners with nothing to pick and every title downloading immediately.
                  An option that can be misused but has a real use gets a warning, not a ban —
                  the note under the picker says what choosing a person costs them. */}
              {serviceAccounts.length > 0 && (
                <optgroup label="Accounts made for this">
                  {serviceAccounts.map((u) => (
                    <option key={u.id} value={u.id}>
                      {u.name}: {accountEffect(u)}
                    </option>
                  ))}
                </optgroup>
              )}
              {people.length > 0 && (
                <optgroup label="People on your server">
                  {people.map((u) => (
                    <option key={u.id} value={u.id}>
                      {u.name}: {accountEffect(u)}
                    </option>
                  ))}
                </optgroup>
              )}
              {/* A saved account the list does not contain — because the fetch failed, or because
                it was since deleted in Overseerr. Without it the select falls back to its first
                option and the screen silently misreports the saved value as "Server default",
                which the next autosave would then WRITE. Keyed on the LIST, not on isError, so
                the deleted-account case is covered by the same three lines. */}
              {userId !== 0 && !chosen && (
                <option value={userId}>Account #{userId}</option>
              )}
            </Select>
          </div>
          {/* Only the ACTION. The dropdown above already states whether this account approves,
              and the summary below states what that means for a title — saying it a third time
              here meant hedging ("usually an admin, so they'll be approved") what the dropdown
              states as fact, and promising "go straight to Radarr/Sonarr", which is Overseerr's
              own setup to decide, not ours. An account that already holds requests needs no line
              at all: the other two have said it. */}
          {chosen &&
            (chosen.auto_approve_movies || chosen.auto_approve_tv) && (
              <p className="text-sm text-muted-foreground">
                Want to check them in Overseerr first?{" "}
                {holdingAccount ? (
                  <>
                    Pick{" "}
                    <strong className="font-medium text-foreground">
                      {holdingAccount.name}
                    </strong>{" "}
                    above.
                  </>
                ) : (
                  <>
                    Make a user there without auto-approve, and pick it here.
                  </>
                )}
              </p>
            )}
          {/* Only when a real person is actually chosen. A title here is usually wanted by
              several people at once while an Overseerr request has one requester, so this is a
              real cost — but it is the owner's server and their call, so it is stated at the
              moment they make it rather than used to remove the option. */}
          {chosen?.is_plex_user && (
            <p className="text-sm text-muted-foreground">
              Every request will show as{" "}
              <strong className="font-medium text-foreground">
                {chosen.name}
              </strong>
              &rsquo;s, count against their quota and notify them, including
              titles they had nothing to do with. A local account in Overseerr
              avoids that.
            </p>
          )}
        </div>
      )}
    </div>
  );
}

export function RequestsSettings({ settings }: { settings: Settings }) {
  // Auto-save: no Save button. Any change persists shortly after you stop (so text fields never
  // save mid-keystroke; toggles feel instant).
  const { form, set, ...save } = useSettingsForm(readForm(settings), (form) => {
    const values: Settings = {
      "requests.enabled": form.enabled,
      "requests.target": form.target,
      "requests.overseerr.request_as_user_id": form.overseerrUserId,
      // Address + API key are owned by Settings → Connections now; this form only saves the
      // request-filing choices (quality profile + folder) and the policy below.
      "requests.radarr.quality_profile_id": form.radarr.qualityProfileId,
      "requests.radarr.root_folder": form.radarr.rootFolder,
      "requests.sonarr.quality_profile_id": form.sonarr.qualityProfileId,
      "requests.sonarr.root_folder": form.sonarr.rootFolder,
      "requests.sonarr.monitor": form.sonarrMonitor,
      "requests.season_count": form.seasonCount,
      "requests.rating_source": form.ratingSource,
      "requests.language_mode": form.languageMode,
      "requests.preferred_languages": form.preferredLanguages,
      "requests.min_rating_other": form.minRatingOther,
      "requests.min_rating": form.minRating,
      "requests.min_votes": form.minVotes,
      "requests.min_demand": form.minDemand,
      "requests.min_year": form.minYear,
      "requests.max_year": form.maxYear,
      "requests.max_per_run": form.maxPerRun,
      "requests.watchlist_mode": form.watchlistMode,
      "requests.watchlist_weekly": form.watchlistWeekly,
      "requests.auto_send": form.autoSend,
      ...writeSavableHolds(form.movieHolds, "movie"),
      ...writeSavableHolds(form.showHolds, "show"),
      "requests.auto_min_demand": form.autoMinDemand,
      "requests.auto_min_rating": form.autoMinRating,
      "requests.tag": form.tag.trim(),
      "requests.auto_user_tag": form.autoUserTag,
      "requests.display_language": form.displayLanguage,
    };
    return values;
  });
  const navigate = useNavigate();
  const { search } = useLocation();
  const viaSeerr = form.target === "overseerr";
  // The MDBList key now lives in Settings → Connections (like TMDB/Trakt). Here we only need to know
  // whether it's set up, so a non-TMDB rating source can warn when it isn't.
  const mdblistConnected = hasMdblist(settings);

  const ratingId = useId();
  const ratingOtherId = useId();
  const addLanguageId = useId();
  const votesId = useId();
  const demandId = useId();
  const yearId = useId();
  const yearMaxId = useId();
  const autoDemandId = useId();
  const autoRatingId = useId();
  const tagId = useId();
  const autoUserTagId = useId();
  const watchlistModeId = useId();
  const watchlistWeeklyId = useId();
  const displayLanguageId = useId();
  const ratingLabel = RATING_LABELS[form.ratingSource];
  // MDBList reports a vote count only for the audience-scored sources; the engine's rating gate
  // skips the vote floor for the two critic scores (`VOTE_SOURCES` in clients/mdblist.py).
  const countsVotes = !["tomatoes", "metacritic"].includes(form.ratingSource);

  // "Connected" for the dropdown fetch means the SAVED settings already have a URL and key on file
  // (the key comes back redacted). A just-typed-but-unsaved value doesn't count — the server reads
  // the saved config to reach the app, so profiles/folders reflect what's saved.
  const {
    radarrReady: radarrConnected,
    sonarrReady: sonarrConnected,
    overseerrReady: overseerrConnected,
  } = requestReadiness(settings);

  // Shared with OverseerrCard's own call — TanStack dedupes on the key, so asking twice costs
  // nothing and neither component has to thread the list through the other.
  const seerrUsers = useSeerrOptions(viaSeerr && overseerrConnected);
  // "Server default" (0) means the account the API key itself is, which the options endpoint names —
  // so the commonest setting resolves to a real row rather than an unknown.
  const effectiveUserId =
    form.overseerrUserId || (seerrUsers.data?.default_user_id ?? -1);
  const chosenAccount = seerrUsers.data?.users.find(
    (u) => u.id === effectiveUserId,
  );
  // `null` = not knowable yet (list still loading, instance unreachable, or an account it will not
  // name). The summary then states what is certain and says nothing about approval, rather than
  // guessing at the one fact on this screen that is expensive to get wrong.
  // Three-valued, matching `accountEffect` — an account can auto-approve films and not shows, and
  // flattening that to a boolean made this summary contradict the card right above it.
  const seerrApproves: "all" | "none" | "partial" | null =
    !viaSeerr || !chosenAccount
      ? null
      : chosenAccount.auto_approve_movies && chosenAccount.auto_approve_tv
        ? "all"
        : !chosenAccount.auto_approve_movies && !chosenAccount.auto_approve_tv
          ? "none"
          : "partial";
  const flow = describeRequestFlow({
    viaSeerr,
    autoSend: form.autoSend,
    everythingAutoSends: autoSendBarsMatchGuardrails({
      autoMinDemand: form.autoMinDemand,
      autoMinRating: form.autoMinRating,
      minDemand: form.minDemand,
      minRating: form.minRating,
    }),
    seerrApproves,
    maxPerRun: form.maxPerRun,
  });

  // Straight to the Connections tab. Each navigation gets a new location key, so a repeated jump
  // still scrolls after the owner has scrolled away; the Defaults tab stays mounted, so this form
  // is exactly as it was when they come back.
  const goToConnections = () =>
    void navigate({ pathname: "/settings/connections", search, hash: "#connections" });


  // The Requests tab has no save bar, so this form shows its own readout there, and only once there
  // is something to say: an idle card doesn't open on an empty status line.
  const inSaveBar = useSaveBarReport("requests", save);

  return (
    <Card>
      <CardContent className="space-y-5 pt-6">
        {!inSaveBar && (save.isPending || save.isError || save.saved) && (
          <div className="sticky top-36 z-10 bg-card/95 py-1 md:top-20"><SaveStatus
            isPending={save.isPending}
            isError={save.isError}
            error={save.error}
            saved={save.saved}
            onRetry={save.retry}
          /></div>
        )}
        <div className="flex items-start justify-between gap-4">
          <div className="space-y-1">
            <p className="font-medium">Find missing titles</p>
            <p className="text-sm text-muted-foreground">
              Requests good picks that aren&rsquo;t in your library, through
              Radarr and Sonarr or Overseerr.
            </p>
          </div>
          <Switch
            checked={form.enabled}
            onCheckedChange={(enabled) => set({ enabled })}
            aria-label="Find missing titles"
          />
        </div>

        {!form.enabled && (
          <p className="text-sm text-muted-foreground">
            Off. Runs won&rsquo;t request anything and nothing new reaches
            your Requests inbox.
          </p>
        )}

        {form.enabled && (
          <div className="space-y-5 border-t pt-5">
            <div className="space-y-2">
              <Segmented<RequestTarget>
                legend="Where requests go"
                value={form.target}
                onChange={(target) => set({ target })}
                options={[
                  { value: "arr", label: "Radarr & Sonarr" },
                  { value: "overseerr", label: "Overseerr / Jellyseerr" },
                ]}
              />
              <p className="text-sm text-muted-foreground">
                {viaSeerr
                  ? "Shortlist files the request in Overseerr. Overseerr picks quality and folder and handles approval, so requests appear next to your users’ own."
                  : "Shortlist adds the title to Radarr or Sonarr itself, using the quality and folder you pick below."}
              </p>
            </div>

            {viaSeerr && !overseerrConnected && (
              <div className="space-y-2 rounded-lg border border-primary/40 bg-primary/5 p-4">
                <p className="text-sm font-medium">
                  Connect Overseerr to start requesting
                </p>
                <p className="text-sm text-muted-foreground">
                  Add its address and API key in Connections, then come back to
                  set the rules. Jellyseerr works the same way.
                </p>
                <Button variant="outline" size="sm" onClick={goToConnections}>
                  Go to Connections
                </Button>
              </div>
            )}
            {!viaSeerr && !radarrConnected && !sonarrConnected && (
              <div className="space-y-2 rounded-lg border border-primary/40 bg-primary/5 p-4">
                <p className="text-sm font-medium">
                  Connect Radarr or Sonarr to start requesting
                </p>
                <p className="text-sm text-muted-foreground">
                  Requests need at least one of them connected. Add its address
                  and API key in the Connections section, then come back here to
                  set the rules.
                </p>
                <Button variant="outline" size="sm" onClick={goToConnections}>
                  Go to Connections
                </Button>
              </div>
            )}

            {viaSeerr ? (
              <OverseerrCard
                userId={form.overseerrUserId}
                onUserChange={(overseerrUserId) => set({ overseerrUserId })}
                connected={overseerrConnected}
                onGoToConnections={goToConnections}
              />
            ) : (
              <div className="grid gap-x-8 gap-y-6 border-t pt-5 lg:grid-cols-2">
                <ArrCard
                  service="radarr"
                  title="Radarr"
                  icon={<Film aria-hidden="true" />}
                  form={form.radarr}
                  onChange={(radarr) => set({ radarr })}
                  connected={radarrConnected}
                  onGoToConnections={goToConnections}
                />
                <ArrCard
                  service="sonarr"
                  title="Sonarr"
                  icon={<Tv aria-hidden="true" />}
                  form={form.sonarr}
                  onChange={(sonarr) => set({ sonarr })}
                  connected={sonarrConnected}
                  onGoToConnections={goToConnections}
                />
              </div>
            )}

            {/* The row editor's rule (`hideShowSeasons`): on the Radarr/Sonarr route there are no seasons to
                choose until Sonarr is set up. */}
            {(viaSeerr || sonarrConnected) && (
              <div className="space-y-3 border-t pt-5">
                <p className="font-medium">How much of a show to grab</p>
                <ShowSeasonsControl
                  mode={form.sonarrMonitor}
                  count={form.seasonCount}
                  target={form.target}
                  onChange={({ mode, count }) =>
                    set({ sonarrMonitor: mode, seasonCount: count })
                  }
                />
              </div>
            )}

            {/* Both tag controls are Arr-only, and hidden rather than disabled on the *seerr route.
                Overseerr's POST /request body carries no tags field at all, so leaving them on
                screen would offer a setting that silently does nothing. The "request as" account on
                the card above is the attribution that replaces them. */}
            {!viaSeerr && (
              <>
                <div className="space-y-2">
                  <Label htmlFor={tagId}>Tag added items</Label>
                  <Input
                    id={tagId}
                    value={form.tag}
                    onChange={(e) => set({ tag: e.target.value })}
                    placeholder="shortlist"
                    className="max-w-xs"
                  />
                  <p className="text-sm text-muted-foreground">
                    Every film or show Shortlist requests gets this tag in
                    Radarr/Sonarr, so you can spot or filter what Shortlist added.
                    Leave blank for no tag.
                  </p>
                </div>

                <div className="flex items-start justify-between gap-4">
                  <div className="space-y-1">
                    <Label htmlFor={autoUserTagId}>Also tag by person</Label>
                    <p className="text-sm text-muted-foreground">
                      Adds the name of whoever a title was picked for as a
                      second tag. Someone with their own tag keeps it. Rows can
                      opt in or out in the row editor.
                    </p>
                  </div>
                  <Switch
                    id={autoUserTagId}
                    checked={form.autoUserTag}
                    onCheckedChange={(on) => set({ autoUserTag: on })}
                    aria-label="Also tag requests with the name of the person they're for"
                  />
                </div>
              </>
            )}

            {/* Deliberately BEFORE Guardrails. Read the other way round, "Minimum rating 7" looked
                like the bar for requesting at all, and the owner only met the second, higher bar two
                fieldsets later. The big choice — sent on its own, or waits for you — comes first;
                the floor underneath both comes after it. */}
            <fieldset className="space-y-4">
              <legend className="w-full border-t pt-5 font-medium">
                Approval
              </legend>
              <div className="flex items-start justify-between gap-4">
                <div className="space-y-1">
                  <p className="text-sm font-medium">
                    Send the strongest titles automatically
                  </p>
                  {/* The live answer to "what happens tonight?", instead of three settings the
                      reader has to combine in their head — see lib/request-flow.ts. */}
                  <p className="text-sm text-muted-foreground">
                    {flow.summary}
                  </p>
                </div>
                <Switch
                  checked={form.autoSend}
                  onCheckedChange={(autoSend) => set({ autoSend })}
                  aria-label="Send the strongest titles automatically"
                />
              </div>

              {/* Named, never blocked: approving twice is a legitimate choice, just almost never a
                  deliberate one. Says how to get to a single gate rather than only that there are two. */}
              {flow.doubleApproval && (
                <p className="rounded-md border border-primary/40 bg-primary/5 p-3 text-sm text-muted-foreground">
                  {flow.doubleApproval}
                </p>
              )}

              {form.autoSend && (
                <>
                  <div className="grid gap-4 sm:grid-cols-2">
                    <div className="space-y-2">
                      <Label htmlFor={autoDemandId}>
                        Send automatically when wanted by
                      </Label>
                      {/* The unit sits beside the box, so the control reads as the sentence its
                          label starts: "wanted by [4] people". Without it the label is a fragment
                          and the number could be anything. */}
                      <div className="flex items-center gap-2">
                        <NumberInput
                          id={autoDemandId}
                          min={1}
                          max={MAX_DEMAND}
                          value={form.autoMinDemand}
                          onCommit={(autoMinDemand) => set({ autoMinDemand })}
                          className="w-24"
                        />
                        <span className="text-sm text-muted-foreground">
                          {form.autoMinDemand === 1 ? "person" : "people"}
                        </span>
                      </div>
                    </div>
                    <div className="space-y-2">
                      <Label htmlFor={autoRatingId}>
                        Send automatically when rated
                      </Label>
                      {/* Names the source the number is measured on — it follows the rating source
                          above, so this reads "or higher on IMDb" when that is what is judging. */}
                      <div className="flex items-center gap-2">
                        <NumberInput
                          id={autoRatingId}
                          min={0}
                          max={MAX_RATING}
                          step={0.1}
                          value={form.autoMinRating}
                          onCommit={(autoMinRating) => set({ autoMinRating })}
                          className="w-24"
                        />
                        <span className="text-sm text-muted-foreground">
                          or higher on {ratingLabel}
                        </span>
                      </div>
                    </div>
                    <p className="text-sm text-muted-foreground sm:col-span-2">
                      Below either number, titles wait for your approval.
                    </p>
                    {/* Weaker than "everything will be sent", on purpose: this fires when EITHER bar
                        is below its guardrail, and one low bar only means that bar never holds a
                        title back. */}
                    {(form.autoMinDemand < form.minDemand ||
                      form.autoMinRating < form.minRating) && (
                      <p
                        role="alert"
                        className="text-sm text-warning sm:col-span-2"
                      >
                        A value below its guardrail has no effect. Raise it above the
                        guardrail to keep a queue to review.
                      </p>
                    )}
                  </div>

                  <div className="space-y-2">
                    {/* Lives here, not in Guardrails: the cap is only ever applied to automatic
                        sends (`request_missing` checks it after the auto bars), and with this
                        switch off it is never reached at all. */}
                    <p className="text-sm font-medium">{MAX_PER_RUN_LABEL}</p>
                    <NumberPresets
                      ariaLabel={MAX_PER_RUN_LABEL}
                      value={form.maxPerRun}
                      presets={MAX_PER_RUN.map((n) => ({ value: n, label: String(n) }))}
                      min={0}
                      max={MAX_PER_RUN_LIMIT}
                      onChange={(maxPerRun) => set({ maxPerRun })}
                    />
                    {/* "per run", not "per night": `max_per_run` is counted once per run, and rows
                        carry their own schedules, so a server can run more than once a night. */}
                    <p className="text-sm text-muted-foreground">
                      Counted across both apps. Titles you approve by hand aren&rsquo;t capped.
                    </p>
                  </div>
                </>
              )}
            </fieldset>

            {/* Only while something can go out on its own: with auto-send off every title already
                waits in the inbox, so there is nothing for these picks to hold. */}
            {form.autoSend && (
              <RequestHoldsField
                movies={form.movieHolds}
                shows={form.showHolds}
                ratingLabel={ratingLabel}
                onMovies={(movieHolds) => set({ movieHolds: capExceptionRating(movieHolds) })}
                onShows={(showHolds) => set({ showHolds: capExceptionRating(showHolds) })}
              />
            )}

            <fieldset className="space-y-4">
              <legend className="w-full border-t pt-5 font-medium">Watchlists</legend>
              <div className="space-y-2">
                <Label htmlFor={watchlistModeId} className="block">
                  Send Watchlist titles
                </Label>
                <Select
                  id={watchlistModeId}
                  className="w-full sm:max-w-xs"
                  value={form.watchlistMode}
                  onChange={(e) => set({ watchlistMode: asWatchlistMode(e.target.value) })}
                >
                  {WATCHLIST_MODES.map((mode) => (
                    <option key={mode.value} value={mode.value}>
                      {mode.label}
                    </option>
                  ))}
                </Select>
                <p className="text-sm text-muted-foreground">
                  {form.watchlistMode === "off"
                    ? "Turn this on to request titles people add to their Plex Watchlist."
                    : "Checked every 30 minutes. Titles already on a Watchlist when you change this wait for you, and titles you deleted before are left out."}
                </p>
                {form.watchlistMode === "send_suggested" && (
                  <p className="text-sm text-muted-foreground">
                    Titles Shortlist showed them in the email or a trailer row are sent. Others wait for you.
                  </p>
                )}
              </div>
              {(form.watchlistMode === "send_all" || form.watchlistMode === "send_suggested") && (
                <div className="space-y-2">
                  <Label htmlFor={watchlistWeeklyId} className="block">
                    Most sent for one person in a week
                  </Label>
                  <NumberInput
                    id={watchlistWeeklyId}
                    min={1}
                    max={MAX_WATCHLIST_WEEKLY}
                    value={form.watchlistWeekly}
                    onCommit={(watchlistWeekly) => set({ watchlistWeekly })}
                    className="w-24"
                  />
                </div>
              )}
            </fieldset>

            <fieldset className="space-y-4">
              <legend className="w-full border-t pt-5 font-medium">Guardrails</legend>
              <p className="text-sm text-muted-foreground">
                The minimum a title must clear to be requested at all.
              </p>

              <div className="space-y-2">
                <Segmented
                  legend="Judge titles by"
                  value={form.ratingSource}
                  options={[
                    { value: "tmdb", label: "TMDB" },
                    { value: "imdb", label: "IMDb" },
                    { value: "tomatoes", label: "Rotten Tomatoes" },
                    { value: "metacritic", label: "Metacritic" },
                    { value: "trakt", label: "Trakt" },
                  ]}
                  onChange={(ratingSource) => set({ ratingSource })}
                />
                {form.ratingSource !== "tmdb" &&
                  (mdblistConnected ? (
                    <p className="text-sm text-muted-foreground">
                      Uses the MDBList key from{" "}
                      <button
                        type="button"
                        onClick={goToConnections}
                        className="font-medium text-primary underline underline-offset-2"
                      >
                        Connections
                      </button>
                      .
                    </p>
                  ) : (
                    <div
                      role="alert"
                      className="space-y-2 rounded-lg border border-warning/40 bg-warning/5 p-4"
                    >
                      <p className="text-sm font-medium">
                        MDBList isn&rsquo;t connected
                      </p>
                      <p className="text-sm text-muted-foreground">
                        {RATING_LABELS[form.ratingSource]} scores come from
                        MDBList. Paste its free API key on the MDBList card in
                        Connections. Without it, TMDB scores are used and this
                        choice has no effect.
                      </p>
                      <Button
                        variant="outline"
                        size="sm"
                        onClick={goToConnections}
                      >
                        Set up MDBList in Connections
                      </Button>
                    </div>
                  ))}
              </div>

              <div className="space-y-2">
                <Segmented
                  legend="Language"
                  value={form.languageMode}
                  options={LANGUAGE_MODES.map((mode) => ({
                    value: mode,
                    label: LANGUAGE_MODE_LABELS[mode],
                  }))}
                  onChange={(languageMode) => set({ languageMode })}
                />
                <p className="text-sm text-muted-foreground">
                  {LANGUAGE_MODE_HINTS[form.languageMode]}
                </p>
                {form.languageMode !== "any" && (
                  <div className="space-y-2 pt-1">
                    <div className="flex flex-wrap items-center gap-2">
                      {form.preferredLanguages.map((code) => (
                        <span
                          key={code}
                          className={cn("inline-flex items-center gap-1.5 rounded-full border py-1 pl-3 pr-1 text-sm", selectedClass)}
                        >
                          {languageName(code)}
                          <span className="font-mono text-xs text-muted-foreground">
                            {code}
                          </span>
                          <Button
                            type="button"
                            variant="ghost"
                            size="sm"
                            className="h-6 w-6 rounded-full p-0"
                            aria-label={`Remove ${languageName(code)}`}
                            onClick={() =>
                              set({
                                preferredLanguages:
                                  form.preferredLanguages.filter(
                                    (c) => c !== code,
                                  ),
                              })
                            }
                          >
                            &times;
                          </Button>
                        </span>
                      ))}
                      <Select
                        compact
                        id={addLanguageId}
                        aria-label="Add a language"
                        className="text-sm"
                        value=""
                        onChange={(e) => {
                          const code = e.target.value;
                          if (!code) return;
                          set({
                            preferredLanguages: [
                              ...form.preferredLanguages,
                              code,
                            ],
                          });
                        }}
                      >
                        <option value="">Add a language…</option>
                        {COMMON_LANGUAGES.filter(
                          (c) => !form.preferredLanguages.includes(c),
                        ).map((c) => (
                          <option key={c} value={c}>
                            {languageName(c)} ({c})
                          </option>
                        ))}
                      </Select>
                    </div>
                    {form.preferredLanguages.length === 0 && (
                      <p role="alert" className="text-sm text-destructive-text">
                        {form.languageMode === "only"
                          ? "With no languages listed, Shortlist will never ask for anything. Add at least one."
                          : "With no languages listed, every title Shortlist can identify a language for counts as another language and has to clear the higher bar."}
                      </p>
                    )}
                  </div>
                )}
              </div>

              <div className="grid gap-4 sm:grid-cols-2">
                <div className="space-y-2">
                  <Label htmlFor={ratingId}>Minimum {ratingLabel} rating</Label>
                  <NumberInput
                    id={ratingId}
                    min={0}
                    max={MAX_RATING}
                    step={0.1}
                    value={form.minRating}
                    onCommit={(minRating) => set({ minRating })}
                    className="w-28"
                  />
                  <p className="text-sm text-muted-foreground">
                    0-10. A title must score at least this to be requested.
                  </p>
                </div>
                {form.languageMode === "prefer" && (
                  <div className="space-y-2">
                    <Label htmlFor={ratingOtherId}>
                      Minimum {ratingLabel} rating, other languages
                    </Label>
                    {/* Blank is null, "follow the minimum rating", never 0: 0 is a real bar that nothing
                        fails, so it would turn "Prefer these" into "Any language" for auto-send. */}
                    <NumberInput
                      optional
                      id={ratingOtherId}
                      aria-label={`Minimum ${ratingLabel} rating, other languages`}
                      min={0}
                      max={MAX_RATING}
                      step={0.1}
                      value={otherLanguageBar(form.minRating, form.minRatingOther)}
                      onCommit={(minRatingOther) => set({ minRatingOther })}
                      placeholder="No limit"
                      className="w-28"
                    />
                    <p className="text-sm text-muted-foreground">
                      {form.minRatingOther === null
                        ? `Minimum rating plus ${OTHER_LANGUAGE_BAR_GAP}. Edit to override.`
                        : "Minimum score for other-language titles to be sent automatically. Below it they wait in your inbox."}
                    </p>
                    {form.minRatingOther !== null && (
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        className="h-auto p-0 text-sm font-medium text-primary underline underline-offset-2"
                        onClick={() => set({ minRatingOther: null })}
                      >
                        Reset to follow minimum rating
                      </Button>
                    )}
                    {form.minRatingOther !== null &&
                      form.minRatingOther < form.minRating && (
                        <p
                          role="alert"
                          className="text-sm text-destructive-text"
                        >
                          This is below your minimum rating of {form.minRating},
                          so it never applies: a title under {form.minRating}{" "}
                          is already out.
                        </p>
                      )}
                  </div>
                )}
                <div className="space-y-2">
                  <Label htmlFor={votesId}>Minimum votes</Label>
                  <NumberInput
                    id={votesId}
                    min={0}
                    max={MAX_VOTES}
                    value={form.minVotes}
                    onCommit={(minVotes) => set({ minVotes })}
                    className="w-28"
                  />
                  {/* Rotten Tomatoes and Metacritic are critics' verdicts, and MDBList reports no
                      vote count for them — `_gate_by_source` skips the floor entirely for those two
                      (`VOTE_SOURCES`). Saying "keeps out obscure titles" there would be a lie. */}
                  <p className="text-sm text-muted-foreground">
                    {countsVotes
                      ? `Keeps out obscure titles with a high ${ratingLabel} score from very few votes.`
                      : `Ignored for ${ratingLabel}, which has no vote count.`}
                  </p>
                </div>
                <div className="space-y-2">
                  <Label htmlFor={demandId}>Wanted by at least</Label>
                  <NumberInput
                    id={demandId}
                    min={1}
                    max={MAX_DEMAND}
                    value={form.minDemand}
                    onCommit={(minDemand) => set({ minDemand })}
                    className="w-28"
                  />
                  {/* Deliberately not "whose picks it appears in": a missing title can never BE
                      anyone's pick (`filter_candidates` drops everything the library lacks). The
                      count is the people Shortlist considered it for — `rows.demand.record_demand`. */}
                  <p className="text-sm text-muted-foreground">
                    Minimum people it must match before Shortlist requests it. 1 = anyone.
                  </p>
                </div>
                <div className="space-y-2">
                  <Label htmlFor={yearId}>Released on or after</Label>
                  <NumberInput
                    optional
                    id={yearId}
                    aria-label="Released on or after"
                    min={0}
                    max={MAX_YEAR}
                    placeholder="Any year"
                    value={form.minYear || null}
                    onCommit={(year) => set({ minYear: year ?? 0 })}
                    className="w-28"
                  />
                  <p className="text-sm text-muted-foreground">
                    Skip anything older than this year. Blank = no lower limit.
                  </p>
                </div>
                <div className="space-y-2">
                  <Label htmlFor={yearMaxId}>Released on or before</Label>
                  <NumberInput
                    optional
                    id={yearMaxId}
                    aria-label="Released on or before"
                    min={0}
                    max={MAX_YEAR}
                    placeholder="Any year"
                    value={form.maxYear || null}
                    onCommit={(year) => set({ maxYear: year ?? 0 })}
                    className="w-28"
                  />
                  <p className="text-sm text-muted-foreground">
                    Skip anything newer than this year. Blank = no upper limit.
                    A show is judged by its first-air year.
                  </p>
                  {form.minYear > 0 &&
                    form.maxYear > 0 &&
                    form.maxYear < form.minYear && (
                      <p className="text-sm text-destructive-text">
                        The latest year is before the earliest, so no titles can match.
                      </p>
                    )}
                </div>
              </div>
            </fieldset>

            <fieldset className="space-y-4">
              <legend className="w-full border-t pt-5 font-medium">Requests page</legend>
              <div className="space-y-2">
                <Label htmlFor={displayLanguageId} className="block">
                  Show titles in
                </Label>
                <Select
                  id={displayLanguageId}
                  className="sm:w-72"
                  value={form.displayLanguage}
                  onChange={(e) => set({ displayLanguage: e.target.value })}
                >
                  {/* A code saved through the API may not be offered here, and must still show. */}
                  {!DISPLAY_LANGUAGES.includes(form.displayLanguage) && (
                    <option value={form.displayLanguage}>{displayLanguageLabel(form.displayLanguage)}</option>
                  )}
                  {DISPLAY_LANGUAGES.map((code) => (
                    <option key={code} value={code}>
                      {displayLanguageLabel(code)}
                    </option>
                  ))}
                </Select>
                <p className="text-sm text-muted-foreground">
                  Covers the title, description and poster, with English where TMDB has no translation.
                </p>
              </div>
            </fieldset>
          </div>
        )}
      </CardContent>
    </Card>
  );
}
