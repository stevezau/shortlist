import { useId, useState } from "react";

import { Button } from "@/components/ui/button";
import { plural } from "@/lib/format";
import { useWatchlistStatus } from "@/lib/queries";
import type { WatchlistStatus } from "@/lib/types";

const WHY: Record<WatchlistStatus["unread"][number]["why"], string> = {
  private: "Hidden or empty",
  not_friend:
    "Not a Plex friend, so their Watchlist can't be read here. Connect Overseerr and have them sign in to it once.",
  failed: "Plex didn’t answer. Shortlist tries again at the next check.",
};

/** Who the last read couldn't see, while watchlist requests are on. Draws nothing when everyone was read. */
export function WatchlistsUnread() {
  const status = useWatchlistStatus().data;
  const [open, setOpen] = useState(false);
  const listId = useId();
  const unread = status?.active ? status.unread : [];
  if (unread.length === 0) return null;
  return (
    <section className="mt-6 rounded-lg border bg-card px-4 py-4 sm:px-5">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h2 className="font-medium">
            Can’t read {unread.length === 1 ? "1 person’s Watchlist" : `${unread.length} people’s Watchlists`}
          </h2>
          {unread.some((person) => person.why === "private") && (
            <p className="text-sm text-muted-foreground">
              A hidden list looks the same as an empty one. They can change this in Plex under Privacy.
            </p>
          )}
        </div>
        <Button
          variant="outline"
          size="sm"
          className="self-start sm:self-auto"
          aria-expanded={open}
          aria-controls={listId}
          onClick={() => setOpen((was) => !was)}
        >
          {open ? "Hide" : "See who"}
        </Button>
      </div>
      {open && (
        <ul id={listId} aria-label={`${plural(unread.length, "person", "people")} not read`} className="mt-3 divide-y border-t">
          {unread.map((person) => (
            <li key={person.user_id} className="flex flex-wrap justify-between gap-x-4 py-2 text-sm">
              <span className="font-medium">{person.name}</span>
              <span className="text-muted-foreground">{WHY[person.why]}</span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
