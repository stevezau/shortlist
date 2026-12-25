import { TriangleAlert, X } from "lucide-react";
import { Link } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { Button } from "@/components/ui/button";
import { useNotifications } from "@/lib/queries";
import { OWNER_SHELF_NOTE_ID, useRetireOwnerNotices } from "@/lib/use-retire-owner-notices";

/**
 * The one caveat that comes with owning the server: Plex cannot hide anyone's row from the admin
 * account, so you see everybody's. Shortlist cannot fix it — it is a Plex limitation — so the honest
 * move is to lead with the notice, say exactly where it shows, why, and what to do about it.
 *
 * Ordered notice → where → why → recommendation, NOT reassurance-first. An earlier version opened
 * with "your Home screen shows only your own row", which is true, load-bearing, and completely
 * buried the thing an owner needs to know; it also offered "turn that toggle off" as though it were
 * the only option.
 *
 * **This note owns its own dismissal.** Clearing the bell alert does NOT retire it, because those
 * are different gestures — see `OWNER_SHELF_NOTE_ID`. The guide's "Leave it — I don't mind seeing
 * them" DOES retire both, since that one is a decision about the fact itself rather than about an
 * alert. It stays reachable afterwards either way: the row editor's placement grid still links to
 * the guide, and /watching-account always renders.
 *
 * Shown on the Users list and on the owner's own page, so it is never more than one click from the
 * switch it is explaining.
 */
export function OwnerNote({ className }: { className?: string }) {
  const notifications = useNotifications();
  const dismiss = useRetireOwnerNotices();

  // Hidden only once the server CONFIRMS the dismissal. Hiding on click would be quicker but would
  // also hide it when the write failed, leaving the owner believing they had silenced something that
  // will be back next reload.
  // Not before the answer either, or a dismissed note flashes on every load. A failed read shows it.
  if (notifications.isPending || notifications.data?.dismissed?.includes(OWNER_SHELF_NOTE_ID)) return null;

  return (
    <div
      className={`flex gap-3 rounded-lg border border-warning/40 bg-warning/5 p-4 text-sm ${className ?? ""}`}
    >
      <TriangleAlert
        className="mt-0.5 h-4 w-4 shrink-0 text-warning"
        aria-hidden="true"
      />
      <div className="min-w-0 flex-1 space-y-2">
        <p className="font-medium">
          Watching on this admin account? You&rsquo;ll see every
          person&rsquo;s row.
        </p>

        <p className="text-muted-foreground">
          Plex cannot hide rows from the owner account, so you see them in each
          library&rsquo;s <strong>Collections</strong> tab and on its{" "}
          <strong>Recommended</strong> shelf.{" "}
          <span className="text-foreground">Not your Home screen</span>: Plex
          keeps the owner&rsquo;s Home separate.
        </p>

        <p className="text-muted-foreground">
          Watch on a second Plex Home account and keep this one for running
          the server. Add it in Plex, and Shortlist copies your watch history
          to it. Or turn off the Recommended shelf placement for these rows.
        </p>

        <div className="flex flex-wrap items-center gap-x-4 gap-y-2 pt-1">
          <Link
            to="/watching-account"
            className="inline-flex items-center gap-1 rounded-sm font-medium text-foreground underline underline-offset-4 hover:no-underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2"
          >
            See the options &rarr;
          </Link>
          <Button
            variant="ghost"
            size="sm"
            className="h-7 gap-1 px-2 text-xs text-muted-foreground hover:text-foreground"
            disabled={dismiss.isPending}
            // Retires the BELL ALERT too, and the asymmetry is deliberate. "Got it — don't show this
            // again" is a considered gesture made while reading the full explanation; leaving the
            // same message sitting in the bell afterwards is just nagging someone who has already
            // said they understand. The other direction still does NOT hold: a bell click is a light
            // "seen it", and letting it delete this explainer is what wiped it off a
            // real Users page within an hour of shipping (see OWNER_SHELF_NOTE_ID).
            onClick={() => dismiss.mutate()}
          >
            <X className="h-3 w-3" aria-hidden="true" />
            Got it, don&rsquo;t show this again
          </Button>
        </div>

        {dismiss.isError && (
          <MutationAlert error={dismiss.error} lead="Couldn’t dismiss this note." fallback="Try again." className="text-xs" />
        )}
      </div>
    </div>
  );
}
