import { Segmented } from "@/components/fields/segmented";
import { Field, SwitchRow } from "@/components/settings/email-account";
import type { Count, Form, SetField } from "@/components/settings/email-form";
import { Input } from "@/components/ui/input";

const COUNTS: { value: Count; label: string }[] = [
  { value: "0", label: "None" },
  ...(["1", "2", "3", "5", "8"] as const).map((count) => ({ value: count, label: count })),
];

/** Settings, Email, "What's in it": how many titles of each kind, and what is said about each. */
export function EmailContents({ form, set }: { form: Form; set: SetField }) {
  return (
    <div className="divide-y">
      <div className="space-y-5 p-4 sm:px-5">
        <div className="space-y-2">
          <Segmented<Count>
            legend="Titles ready to watch"
            value={form.readyCount}
            options={COUNTS}
            onChange={(value) => set("readyCount", value)}
          />
          <p className="text-sm text-muted-foreground">
            From each person’s own rows, favouring the libraries they’ve watched lately, and leaving out what they’ve watched or blocked.
          </p>
        </div>
        <div className="space-y-2">
          <Segmented<Count>
            legend="Titles to request"
            value={form.count}
            options={COUNTS}
            onChange={(value) => set("count", value)}
          />
          <p className="text-sm text-muted-foreground">Titles they’d like that your server doesn’t have.</p>
        </div>
        {form.count !== "0" && (
          <Segmented<Form["requestIn"]>
            legend="How they request one"
            value={form.requestIn}
            options={[
              { value: "plex", label: "Plex Watchlist" },
              { value: "overseerr", label: "Overseerr" },
            ]}
            onChange={(value) => set("requestIn", value)}
          />
        )}
        {form.count !== "0" && form.requestIn === "overseerr" && (
          <Field id="email-overseerr-url" label="Web address of Overseerr">
            <Input
              id="email-overseerr-url"
              type="url"
              value={form.overseerrUrl}
              placeholder="https://requests.example.com"
              aria-describedby="email-overseerr-url-hint"
              onChange={(event) => set("overseerrUrl", event.target.value)}
            />
            <p id="email-overseerr-url-hint" className="text-sm text-muted-foreground">
              The address people use to open Overseerr, Jellyseerr or Seerr away from your home.
            </p>
          </Field>
        )}
        <Segmented<Form["media"]>
          legend="Movies or shows"
          value={form.media}
          options={[
            { value: "both", label: "Both" },
            { value: "movie", label: "Movies" },
            { value: "show", label: "Shows" },
          ]}
          onChange={(value) => set("media", value)}
        />
        {form.media === "both" && (
          <SwitchRow
            id="email-one-of-each"
            label="At least one of each"
            hint="Swaps the last title when a part would be all movies or all shows."
            checked={form.oneOfEach}
            onChange={(on) => set("oneOfEach", on)}
          />
        )}
      </div>
      <section aria-labelledby="email-each-heading" className="space-y-3 p-4 sm:px-5">
        <h3 id="email-each-heading" className="text-sm font-semibold">
          On each title
        </h3>
        <SwitchRow
          id="email-descriptions"
          label="What it’s about"
          hint="A sentence or two, from your library or TMDB."
          checked={form.descriptions}
          onChange={(on) => set("descriptions", on)}
        />
        <SwitchRow id="email-reasons" label="Why it was picked" checked={form.reasons} onChange={(on) => set("reasons", on)} />
        <SwitchRow id="email-genres" label="Genres" checked={form.genres} onChange={(on) => set("genres", on)} />
        <SwitchRow
          id="email-kind-labels"
          label="Movie or Show label"
          hint="Only in an email that has both."
          checked={form.kindLabels}
          onChange={(on) => set("kindLabels", on)}
        />
        <SwitchRow
          id="email-imdb-links"
          label="Scores and links"
          hint="IMDb and Rotten Tomatoes. Titles to request need MDBList for a score."
          checked={form.imdbLinks}
          onChange={(on) => set("imdbLinks", on)}
        />
      </section>
    </div>
  );
}
