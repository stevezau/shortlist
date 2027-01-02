import { useId } from "react";

import { NumberInput } from "@/components/fields/number-input";
import { NumberPresets } from "@/components/fields/number-presets";
import { RequestHoldsField } from "@/components/fields/request-holds-field";
import { SettingsPanel, SettingsSection } from "@/components/settings/section-layout";
import { SettingDisclosure } from "@/components/settings/setting-disclosure";
import { RequestLanguage } from "@/components/settings/requests/request-language";
import { RequestRules } from "@/components/settings/requests/request-rules";
import {
  ANCHOR,
  MAX_DEMAND,
  MAX_PER_RUN_LIMIT,
  MAX_RATING,
  PageLink,
  TurnOnFirst,
} from "@/components/settings/requests/shared";
import { capExceptionRating, type RequestsFormState } from "@/components/settings/requests/use-requests-form";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { useCollections } from "@/lib/queries";
import { holdsSummary } from "@/lib/requests/request-holds";
import { DISPLAY_LANGUAGES, displayLanguageLabel } from "@/lib/requests/request-language";
import { rowsThatSend } from "@/lib/requests/without-asking";

const MAX_PER_RUN = [3, 5, 10];
const MAX_PER_RUN_LABEL = "Most in one run";

/** What counts as strongest: the higher numbers a title clears to be requested without asking. */
function Strongest({ requests }: { requests: RequestsFormState }) {
  const { form, set, ratingLabel } = requests;
  const autoDemandId = useId();
  const autoRatingId = useId();
  // A row with its own setting goes by these numbers too, and when the rows can't be read one may.
  const rows = useCollections();
  const used = form.autoSend || rows.isError || Boolean(rowsThatSend(rows.data, form.autoSend));

  if (!used)
    return (
      <div className="space-y-1 p-4 sm:px-5">
        <h3 className="font-medium">What counts as strongest</h3>
        <p className="text-sm text-muted-foreground">
          {/* Blank until the rows are read, as one of them may go by these. */}
          {rows.isPending ? (
            "\u00a0"
          ) : (
            <>
              Not used while titles your rows find wait for you.{" "}
              <PageLink to="requests">Change that under Basics</PageLink>
            </>
          )}
        </p>
      </div>
    );

  return (
    <div className="space-y-4 p-4 sm:px-5">
      <div className="space-y-1">
        <h3 className="font-medium">What counts as strongest</h3>
        <p className="text-sm text-muted-foreground">
          {form.autoSend
            ? "Titles your rows find go without asking you when they reach both numbers."
            : "A row with Send automatically on sends the titles that reach both numbers."}
        </p>
      </div>
      <div className="grid gap-4 sm:grid-cols-2">
        <div className="space-y-2">
          <Label htmlFor={autoDemandId}>Wanted by</Label>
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
          <Label htmlFor={autoRatingId}>Rated</Label>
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
          Below either number, titles wait for you.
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
            A number below your rules has no effect. Raise it above your
            rules to keep a queue to review.
          </p>
        )}
      </div>

      <div className="space-y-2">
        {/* Lives here, not in the rules below: the cap is only ever applied to automatic
            sends (`request_missing` checks it after the auto bars), and with nothing
            sending on its own it is never reached at all. */}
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
    </div>
  );
}

/** The limits that hold whoever wants the title: its language, and the genres and tags the owner decides on. */
function EveryTitle({ requests }: { requests: RequestsFormState }) {
  const { form, set, ratingLabel } = requests;
  return (
    <div>
      <div className="space-y-4 p-4 sm:px-5">
        <div className="space-y-1">
          <h3 className="font-medium">Limits for every title</h3>
          <p className="text-sm text-muted-foreground">
            Shortlist doesn’t offer people a title these rule out, or send one without asking you.
          </p>
        </div>
        <RequestLanguage requests={requests} />
      </div>
      <SettingDisclosure
        title="Always ask me about these"
        description={holdsSummary(form.movieHolds, form.showHolds)}
        value="Change"
      >
        <div id="request-genres" className={ANCHOR}>
          <RequestHoldsField
            movies={form.movieHolds}
            shows={form.showHolds}
            ratingLabel={ratingLabel}
            onMovies={(movieHolds) => set({ movieHolds: capExceptionRating(movieHolds) })}
            onShows={(showHolds) => set({ showHolds: capExceptionRating(showHolds) })}
          />
        </div>
      </SettingDisclosure>
    </div>
  );
}

/** Which titles: limits for every title, rules for the ones nobody asked for, and the card language. */
export function TitlesPage({ requests }: { requests: RequestsFormState }) {
  const { form, set } = requests;
  const displayLanguageId = useId();

  return (
    <SettingsSection id="request-titles" title="Which titles">
      {!form.enabled ? (
        <TurnOnFirst />
      ) : (
        <SettingsPanel>
          <EveryTitle requests={requests} />
          <RequestRules requests={requests} />
          <Strongest requests={requests} />
          <div className="space-y-4 p-4 sm:px-5">
            <h3 className="font-medium">Requests page</h3>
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
          </div>
        </SettingsPanel>
      )}
    </SettingsSection>
  );
}
