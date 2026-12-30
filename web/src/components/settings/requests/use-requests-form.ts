import { useLocation, useNavigate } from "react-router";

import type { RatingSource } from "@/lib/requests/rating-sources";
import { RATING_LABELS, RATING_SOURCES } from "@/lib/requests/rating-sources";
import { DEFAULT_DISPLAY_LANGUAGE, asLanguageMode, type LanguageMode } from "@/lib/requests/request-language";
import { readLanguages, readOptionalNumber, requestReadiness } from "@/lib/requests/requests";
import { useSettingsForm } from "@/lib/autosave";
import { settingBool, settingNumber, settingString } from "@/lib/format";
import { readHolds, writeHolds, type HoldDraft, type HoldMedia } from "@/lib/requests/request-holds";
import { useSeerrOptions } from "@/lib/queries";
import { autoSendBarsMatchGuardrails, describeRequestFlow } from "@/lib/requests/request-flow";
import type { SonarrMonitor } from "@/lib/requests/sonarr-monitor";
import { asSeasonCount, asSonarrMonitor } from "@/lib/requests/sonarr-monitor";
import { hasMdblist } from "@/lib/rows/sources";
import { MAX_RATING } from "@/components/settings/requests/shared";
import type { Settings } from "@/lib/types";

export type ArrForm = {
  qualityProfileId: number;
  rootFolder: string;
};

/** Where a request is filed. "arr" posts to Radarr/Sonarr; "overseerr" hands the title to
 *  Overseerr/Jellyseerr and lets IT drive them. Exclusive — never both. */
export type RequestTarget = "arr" | "overseerr";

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
export function capExceptionRating(draft: HoldDraft): HoldDraft {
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

/** The one autosave form behind Basics, Which titles and Download options, and what those pages derive from it.
 *  Held above the pages so a move between them loses nothing. */
export function useRequestsForm(settings: Settings) {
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
  // still scrolls after the owner has scrolled away; the Requests tab stays mounted, so this form
  // is exactly as it was when they come back.
  const goToConnections = () =>
    void navigate({ pathname: "/settings/connections", search, hash: "#connections" });

  return {
    form,
    set,
    save,
    viaSeerr,
    mdblistConnected,
    ratingLabel,
    countsVotes,
    radarrConnected,
    sonarrConnected,
    overseerrConnected,
    flow,
    goToConnections,
  };
}

export type RequestsFormState = ReturnType<typeof useRequestsForm>;
