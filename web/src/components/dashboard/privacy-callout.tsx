import { Link } from "react-router";

import { Button } from "@/components/ui/button";
import { profileLabel } from "@/lib/people/user-profile";
import { cannotHide, exposureSentence, nobodyChecked, rowsNotHidden } from "@/lib/privacy/privacy-attention";
import { nameList } from "@/lib/runs/run-privacy";
import type { PrivacyStatus } from "@/lib/types";

/**
 * The one place the dashboard says an account cannot be hidden from, in one line with a way out.
 *
 * Only for the two states no run can fix: Plex refuses hide rules for an account with a Restriction
 * Profile, and fails on a filter with a raw "&" in a label. A merely missing rule is not here — the
 * next run merges it back, and the Privacy cell above already counts it. The figure is in ROWS, the
 * same one the Users and Privacy pages use.
 */
export function PrivacyCallout({ status }: { status: PrivacyStatus | undefined }) {
  if (!status || status.error) return null;
  const stuck = cannotHide(status);
  if (stuck.length === 0) return null;
  const nameOf = (account: (typeof stuck)[number]) => account.display_name || account.user;
  const refused = stuck.filter((account) => account.state === "refused_by_plex");
  const unreadable = stuck.filter((account) => account.state === "unreadable_filter");
  const onlyRefused = refused.length === 1 ? refused[0] : undefined;
  // Rows the account can see anyway, or may see because nobody could check.
  const exposed = onlyRefused ? rowsNotHidden(onlyRefused, status) : 0;
  const seen = (account: (typeof stuck)[number]) => exposureSentence(nameOf(account), account, status);

  return (
    <div
      role="status"
      data-testid="privacy-callout"
      className="flex flex-wrap items-center gap-x-4 gap-y-2 rounded-xl border border-warning/30 bg-warning/10 px-4 py-2.5"
    >
      <div className="min-w-0 flex-1 basis-72 space-y-1 text-sm [overflow-wrap:anywhere]">
        {refused.length > 0 && (
          <p>
            {onlyRefused ? (
              <>
                <strong className="font-semibold">{nameOf(onlyRefused)}</strong>’s Plex Restriction Profile
                {onlyRefused.restriction_profile ? ` (${profileLabel(onlyRefused.restriction_profile)})` : ""} blocks share filters
                {exposed === 0
                  ? "."
                  : nobodyChecked(onlyRefused, status)
                    ? `. ${seen(onlyRefused)}.`
                    : `, so ${seen(onlyRefused)}.`}
              </>
            ) : (
              <>
                Plex Restriction Profiles block share filters for{" "}
                <strong className="font-semibold">{nameList(refused.map(nameOf))}</strong>.
              </>
            )}
          </p>
        )}
        {unreadable.length > 0 && (
          <p>
            Plex can’t read the share filter on{" "}
            <strong className="font-semibold">{nameList(unreadable.map(nameOf))}</strong>: a label there has an
            “&amp;” in its name. Rename it and the next run hides the rows.
          </p>
        )}
      </div>
      <Button asChild variant="outline" size="sm">
        <Link to="/privacy">How to fix in Plex →</Link>
      </Button>
    </div>
  );
}
