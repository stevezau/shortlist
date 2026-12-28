import { useId, useRef, useState } from "react";
import { Link } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useRenameSeason, useSeasons } from "@/lib/queries";
import { emojiProblem, nameClash } from "@/lib/seasons/season-draft";
import type { Season, SeasonName } from "@/lib/types";

/**
 * Rename a built-in season (#335), so `{season}` reads in the owner's language: Christmas as "Jul".
 *
 * Only its name and emoji: a built-in's dates and films are the same on every server.
 *
 * Mounted only while open, so each opening starts from the season, not a stale draft.
 */
export function SeasonRenameDialog({
  season,
  onClose,
  onCloseAutoFocus,
  onRenamed,
}: {
  season: Season;
  onClose: () => void;
  /** Where focus goes once the dialog has gone (Radix's `onCloseAutoFocus`). */
  onCloseAutoFocus: (event: Event) => void;
  onRenamed: (renamed: Season) => void;
}) {
  const [name, setName] = useState(season.name);
  const [emoji, setEmoji] = useState(season.emoji);
  const nameInput = useRef<HTMLInputElement>(null);
  const catalogue = useSeasons();
  const rename = useRenameSeason();
  const ids = { emoji: useId(), name: useId(), hint: useId(), problem: useId() };

  const clash = nameClash(name, catalogue.data ?? [], season.slug);
  const nameProblem = !name.trim()
    ? "Add a name."
    : clash
      ? `There’s already a season called “${clash}”. Pick another name.`
      : null;
  const emojiError = emojiProblem(emoji);
  const problem = nameProblem ?? emojiError;
  const original = season.original_name;

  const save = (body: SeasonName) => rename.mutate({ slug: season.slug, body }, { onSuccess: onRenamed });

  return (
    // Closing doesn't cancel a save in flight, so the dialog stays to report how it went.
    <Dialog open onOpenChange={(open) => !open && !rename.isPending && onClose()}>
      <DialogContent
        className="w-[calc(100%-2rem)]"
        onOpenAutoFocus={(event) => {
          event.preventDefault();
          nameInput.current?.select();
        }}
        onCloseAutoFocus={onCloseAutoFocus}
      >
        <DialogHeader>
          <DialogTitle>Rename {season.name}</DialogTitle>
          <DialogDescription>
            Its dates and films stay the same. To have built-in and ready-made seasons in your language,{" "}
            <Link
              to="/settings/defaults#row-language"
              target="_blank"
              rel="noreferrer"
              className="underline underline-offset-2 hover:text-foreground"
            >
              choose a language
            </Link>
            .
          </DialogDescription>
        </DialogHeader>
        <form
          className="space-y-4"
          onSubmit={(event) => {
            event.preventDefault();
            if (!problem && !rename.isPending) save({ name: name.trim(), emoji: emoji.trim() });
          }}
        >
          <div className="space-y-2">
            <div className="flex gap-3">
              <div className="w-20 shrink-0 space-y-1">
                <Label htmlFor={ids.emoji}>Emoji</Label>
                <Input
                  id={ids.emoji}
                  value={emoji}
                  onChange={(event) => setEmoji(event.target.value)}
                  aria-invalid={emojiError !== null}
                  aria-describedby={emojiError ? ids.problem : undefined}
                  className="text-center text-lg"
                />
              </div>
              <div className="min-w-0 flex-1 space-y-1">
                <Label htmlFor={ids.name}>Season name</Label>
                <Input
                  ref={nameInput}
                  id={ids.name}
                  value={name}
                  maxLength={40}
                  onChange={(event) => setName(event.target.value)}
                  aria-invalid={nameProblem !== null}
                  aria-describedby={nameProblem ? `${ids.problem} ${ids.hint}` : ids.hint}
                />
              </div>
            </div>
            {problem && (
              <p id={ids.problem} role="alert" className="text-sm text-destructive-text">
                {problem}
              </p>
            )}
            <p id={ids.hint} className="text-sm text-muted-foreground">
              Every row with <code>{"{season}"}</code> or <code>{"{season_emoji}"}</code> in its name changes on its
              next run.
            </p>
          </div>
          {rename.error && (
            <MutationAlert
              error={rename.error}
              fallback="Couldn’t rename the season. Check Shortlist is running, then try again."
            />
          )}
          <DialogFooter className="gap-2">
            {original && (
              <Button
                type="button"
                variant="ghost"
                className="sm:mr-auto"
                disabled={rename.isPending}
                onClick={() => save({ name: original.name, emoji: original.emoji })}
              >
                Use the original name
              </Button>
            )}
            <Button type="button" variant="outline" disabled={rename.isPending} onClick={onClose}>
              Cancel
            </Button>
            <Button type="submit" disabled={problem !== null} loading={rename.isPending}>
              Save
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
