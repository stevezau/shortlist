import { useId } from "react";

import { NumberInput } from "@/components/fields/number-input";
import { Segmented } from "@/components/fields/segmented";
import {
  ANCHOR,
  MAX_DEMAND,
  MAX_RATING,
  MAX_VOTES,
  MAX_YEAR,
} from "@/components/settings/requests/shared";
import type { RequestsFormState } from "@/components/settings/requests/use-requests-form";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { RATING_LABELS } from "@/lib/requests/rating-sources";
import { OTHER_LANGUAGE_BAR_GAP, otherLanguageBar } from "@/lib/requests/request-language";
import { cn } from "@/lib/utils";

/** The least a run needs before it lists a title nobody asked for. */
export function RequestRules({ requests }: { requests: RequestsFormState }) {
  const { form, set, mdblistConnected, ratingLabel, countsVotes, goToConnections } = requests;
  const headingId = useId();
  const ratingId = useId();
  const ratingOtherId = useId();
  const votesId = useId();
  const demandId = useId();
  const yearId = useId();
  const yearMaxId = useId();

  return (
    <section aria-labelledby={headingId} className="space-y-4 p-4 sm:px-5">
      <h3 id={headingId} className="font-medium">
        Rules for titles your rows find
      </h3>
      <p className="text-sm text-muted-foreground">
        A run lists a title on the Requests page only when it passes these. Titles people ask for don’t have to.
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

      <div className="grid gap-4 sm:grid-cols-2">
        <div id="request-min-rating" className={cn("space-y-2", ANCHOR)}>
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
                : "Minimum score for other-language titles to be sent automatically. Below it they wait on the Requests page."}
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
    </section>
  );
}
