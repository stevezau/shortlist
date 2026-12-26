import { ExternalLink, RefreshCw } from "lucide-react";
import { useId } from "react";
import { Link } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { PLEX_USERS_URL } from "@/components/user-detail/off-banner";
import { UserAvatar } from "@/components/user-avatar";
import { UserBadges } from "@/components/user-badges";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { plural } from "@/lib/format";
import { usePatchUser, useStartRun } from "@/lib/queries";
import type { User } from "@/lib/types";
import { profileBlocksRows, userState } from "@/lib/people/user-state";
import { personName } from "@/lib/people/user-names";

/** The user page's identity header: avatar, status badges, stats, pause toggle, and Run now. */
export function UserDetailHeader({ user }: { user: User }) {
  const patchUser = usePatchUser();
  const startRun = useStartRun();
  const activeId = useId();
  const pausedId = useId();
  // The same state the Users list shows. `enabled` (does this person get a Shortlist row at all) and
  // `paused` (temporarily skipped on runs) are different switches; Off makes Paused moot, so an Off
  // person never shows an "Active" control that lies.
  const state = userState(user);
  const off = state === "off";
  const paused = state === "paused";
  const name = personName(user);
  const profileBlocked = profileBlocksRows(user);
  // A plainly switched-off person needs no reason here: the banner says so and "Turn on" sits beside Run now.
  const offReason = user.departed
    ? "No longer on this Plex server"
    : profileBlocked
      ? `Clear ${name}’s Restriction Profile in Plex first`
      : null;

  // Left out when unknown: an em dash in a sentence reads as a hole.
  const meta: string[] = [];
  if (user.display_name && user.display_name !== user.username) meta.push(`Plex username: ${user.username}`);
  if (user.picks_watched_30d !== null) {
    meta.push(`${plural(user.picks_watched_30d, "pick")} watched in 30 days`);
  }

  return (
    <div className="space-y-4">
      <header className="flex flex-wrap items-center justify-between gap-4">
        <div className="flex w-full min-w-0 items-start gap-3 lg:w-auto lg:flex-1">
          <UserAvatar userId={user.id} name={name} size="lg" />
          <div className="min-w-0 space-y-1">
            <div className="flex flex-wrap items-center gap-3">
              <h1 className="min-w-0 break-words text-2xl font-semibold tracking-tight">
                {/* The breadcrumb shares the title line, so this page's title sits at the same height as
                    every other page's. */}
                <Link to="/users" className="font-normal text-muted-foreground hover:text-foreground">
                  Users
                </Link>
                <span className="font-normal text-faint-foreground">{" / "}</span>
                {name}
              </h1>
              <UserBadges user={user} />
              {paused && <Badge variant="warning">Paused</Badge>}
            </div>
            {meta.length > 0 && <p className="break-words text-sm text-muted-foreground">{meta.join(", ")}</p>}
          </div>
        </div>
        <div className="flex flex-wrap items-start gap-x-4 gap-y-2">
          {!off && (
            <div className="flex items-center gap-3 text-sm">
              <label className="flex items-center gap-3">
                <span id={activeId} className="font-medium">Active</span>
                <Switch
                  checked={!paused}
                  onCheckedChange={(active) =>
                    patchUser.mutate({
                      id: user.id,
                      patch: { prefs: { paused: !active } },
                    })
                  }
                  aria-labelledby={activeId}
                  aria-describedby={paused ? pausedId : undefined}
                />
              </label>
              {paused && (
                <span id={pausedId} className="text-muted-foreground">
                  Their rows are off Home and runs skip them until you resume.
                </span>
              )}
            </div>
          )}
          <div className="text-right">
            <Button
              variant="secondary"
              onClick={() => startRun.mutate({ user_ids: [user.id] })}
              loading={startRun.isPending}
              disabled={off}
              aria-label={`Run for ${name}`}
              title={`Rebuild ${name}’s rows only.`}
            >
              {!startRun.isPending && <RefreshCw aria-hidden="true" />}
              Run now
            </Button>
            {off && offReason && <p className="mt-1 text-xs text-muted-foreground">{offReason}</p>}
          </div>
          {/* "Turn on" only where it changes something. A Restriction Profile keeps the person Off
              whatever `enabled` says (`userState`), so a Turn on there would save and still read Off:
              the honest action is the fix in Plex. */}
          {off && !profileBlocked && !user.departed && (
            <Button
              onClick={() => patchUser.mutate({ id: user.id, patch: { enabled: true } })}
              loading={patchUser.isPending}
            >
              Turn on
            </Button>
          )}
          {off && profileBlocked && !user.departed && (
            <Button asChild>
              <a href={PLEX_USERS_URL} target="_blank" rel="noreferrer">
                Fix in Plex
                <ExternalLink aria-hidden="true" />
              </a>
            </Button>
          )}
        </div>
      </header>

      {/* Runs are watched on the Runs page — the Dashboard is the watch-tracking report and shows
          nothing live, so pointing there sent people somewhere the run never appears. */}
      {startRun.isSuccess && (
        <p className="text-sm text-muted-foreground">
          Run started for {name} only. Follow it on{" "}
          <Link to="/runs" className="font-medium underline">
            Runs
          </Link>
          .
        </p>
      )}

      {/* A run that fails to start says exactly why, rather than the button simply stopping. */}
      {startRun.isError && (
        <MutationAlert
          error={startRun.error}
          fallback="Couldn’t start the run. Try again."
        />
      )}

      {patchUser.isError && (
        <MutationAlert
          error={patchUser.error}
          lead={off ? "They are still off." : paused ? "They are still paused." : "They are still active."}
          fallback="Couldn’t save the change. Try again."
          onRetry={() => {
            const last = patchUser.variables;
            if (last) patchUser.mutate(last);
          }}
        />
      )}
    </div>
  );
}
