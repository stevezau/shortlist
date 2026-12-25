import { useId } from "react";
import { Link } from "react-router";

import { NumberInput } from "@/components/number-input";
import { ChosenItem } from "@/components/rows/seasons/season-search";
import { SeasonPicksPicker } from "@/components/rows/seasons/season-picks-picker";
import { SeasonTagPicker } from "@/components/rows/seasons/season-tag-picker";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { TMDB_MOVIE_GENRES } from "@/lib/season-draft";
import { CONNECTIONS_SETTINGS } from "@/lib/row-kinds";
import { selectsNothing, type PendingTheme } from "@/lib/themes";
import type { CollectionInput, Theme, ThemeRules } from "@/lib/types";

/** The API's limits on a theme's name and emoji (`ThemeIn`). */
const MAX_NAME = 60;
const MAX_EMOJI = 8;

function blankTheme(media: CollectionInput["media"]): Theme {
  return {
    id: null,
    slug: "",
    name: "",
    emoji: null,
    brief: "",
    origin: "manual",
    media: media === "both" ? ["movie", "show"] : [media],
    tags: [],
    genres: [],
    excluded_genres: [],
    collections: [],
    picks: [],
    rules: {},
    content_hash: "",
    ai_tokens: 0,
    stats: {},
  };
}

type RuleKey = "max_runtime" | "min_year" | "max_year" | "min_rating" | "min_votes";

/** A limit's number, or null for none: the response type is open, so the value is checked, not assumed. */
function ruleValue(rules: ThemeRules, key: RuleKey): number | null {
  const value = rules[key];
  return typeof value === "number" ? value : null;
}

/** The bounds are the ones the API takes for a theme's rules (`RulesIO`). */
const RULE_FIELDS: { key: RuleKey; label: string; min: number; max?: number; step?: number }[] = [
  { key: "max_runtime", label: "Longest it can run (minutes)", min: 1 },
  { key: "min_year", label: "Earliest release year", min: 1850, max: 2200 },
  { key: "max_year", label: "Latest release year", min: 1850, max: 2200 },
  { key: "min_rating", label: "Lowest rating (0 to 10)", min: 0, max: 10, step: 0.1 },
  { key: "min_votes", label: "Fewest votes on TMDB", min: 0 },
];

/**
 * An AI row's list, written by hand: for a server with no AI provider, where "Write the list" is not on
 * offer. The same fields the AI fills — a name, TMDB tags, genres, limits and titles — saved with the row
 * and costing nothing.
 */
export function AiHandEdit({
  input,
  saved,
  pending,
  onPending,
}: {
  input: CollectionInput;
  saved: Theme | null;
  pending: PendingTheme | null;
  onPending: (next: PendingTheme) => void;
}) {
  const nameId = useId();
  const emojiId = useId();
  const genreId = useId();
  const draft = pending?.draft ?? saved ?? blankTheme(input.media);
  // A genre is only ever looked up for films, so on a TV row it can add nothing.
  const showsOnly = input.media === "show";
  const update = (patch: Partial<Theme>) =>
    onPending({ draft: { ...draft, ...patch, origin: "manual" }, stats: null, origin: "manual" });

  return (
    <div className="space-y-5">
      <p className="rounded-md bg-muted/60 px-3 py-2 text-sm text-muted-foreground">
        Built by hand (no AI provider). Add one in{" "}
        <Link to={CONNECTIONS_SETTINGS} className="underline underline-offset-2 hover:text-foreground">
          Settings → Connections
        </Link>{" "}
        to have the AI write it.
      </p>

      <div className="grid gap-4 sm:grid-cols-[minmax(0,1fr)_8rem]">
        <div className="space-y-2">
          <Label htmlFor={nameId}>Theme name</Label>
          <Input
            id={nameId}
            value={draft.name}
            maxLength={MAX_NAME}
            onChange={(event) => update({ name: event.target.value })}
            placeholder="e.g. Heist films"
          />
        </div>
        <div className="space-y-2">
          <Label htmlFor={emojiId}>Emoji</Label>
          <Input
            id={emojiId}
            value={draft.emoji ?? ""}
            maxLength={MAX_EMOJI}
            onChange={(event) => update({ emoji: event.target.value || null })}
          />
        </div>
      </div>

      <SeasonTagPicker tags={draft.tags} onChange={(tags) => update({ tags })} perTag={undefined} counting={false} media={input.media} />

      {(!showsOnly || draft.genres.length > 0) && (
        <section className="space-y-3">
          <h4 className="text-sm font-semibold">Genres</h4>
          <p className="text-sm text-muted-foreground">
            {showsOnly ? "Genres add films only, so they add nothing to this row." : "Adds that genre's well-rated films."}
          </p>
          {!showsOnly && (
            <div className="space-y-2">
              <Label htmlFor={genreId}>Add a genre</Label>
              <Select
                id={genreId}
                value=""
                onChange={(event) => {
                  const genre = event.target.value;
                  if (genre && !draft.genres.includes(genre)) update({ genres: [...draft.genres, genre] });
                }}
              >
                <option value="">Choose a genre</option>
                {TMDB_MOVIE_GENRES.map((genre) => (
                  <option key={genre.id} value={genre.name.toLowerCase()}>
                    {genre.name}
                  </option>
                ))}
              </Select>
            </div>
          )}
          {draft.genres.length === 0 ? (
            <p className="text-sm text-muted-foreground">No genres yet.</p>
          ) : (
            <ul aria-label="Chosen genres" className="flex flex-wrap gap-1.5">
              {draft.genres.map((genre) => (
                <ChosenItem
                  key={genre}
                  removeLabel={`Remove genre ${genre}`}
                  onRemove={() => update({ genres: draft.genres.filter((g) => g !== genre) })}
                >
                  {TMDB_MOVIE_GENRES.find((g) => g.name.toLowerCase() === genre)?.name ?? genre}
                </ChosenItem>
              ))}
            </ul>
          )}
        </section>
      )}

      <section className="space-y-3">
        <h4 className="text-sm font-semibold">Limits</h4>
        <p className="text-sm text-muted-foreground">Leave a box empty for no limit.</p>
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {RULE_FIELDS.map(({ key, label, min, max, step }) => (
            <RuleField
              key={key}
              label={label}
              min={min}
              max={max}
              step={step}
              value={ruleValue(draft.rules, key)}
              onChange={(value) => update({ rules: { ...draft.rules, [key]: value } })}
            />
          ))}
        </div>
      </section>

      <SeasonPicksPicker
        media={input.media}
        picks={draft.picks.map((pick) => ({
          tmdb_id: pick.tmdb_id,
          media_type: pick.media,
          title: pick.title,
          year: pick.year ?? null,
        }))}
        onChange={(picks) =>
          update({
            // The picker hands back the whole list. A title already on it keeps who chose it and why.
            picks: picks.map(
              (pick) =>
                draft.picks.find((old) => old.tmdb_id === pick.tmdb_id && old.media === pick.media_type) ?? {
                  tmdb_id: pick.tmdb_id,
                  media: pick.media_type,
                  origin: "owner",
                  reason: null,
                  title: pick.title,
                  year: pick.year ?? null,
                },
            ),
          })
        }
      />

      {selectsNothing(showsOnly ? { ...draft, media: ["show"] } : draft) && (
        <p className="text-sm text-muted-foreground">
          {showsOnly ? "Add a tag or title." : "Add a tag, genre or title."}
        </p>
      )}
    </div>
  );
}

function RuleField({
  label,
  min,
  max,
  step,
  value,
  onChange,
}: {
  label: string;
  min: number;
  max?: number;
  step?: number;
  value: number | null;
  onChange: (value: number | null) => void;
}) {
  const id = useId();
  return (
    <div className="space-y-2">
      <Label htmlFor={id}>{label}</Label>
      <NumberInput
        optional
        id={id}
        min={min}
        max={max}
        step={step}
        value={value}
        onCommit={onChange}
      />
    </div>
  );
}
