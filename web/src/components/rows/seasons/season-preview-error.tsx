import { Link } from "react-router";

import { Button } from "@/components/ui/button";
import { ApiError, ERROR_CODE, apiErrorMessage } from "@/lib/api";
import { needsSetup } from "@/lib/seasons/season-draft";

const LINK =
  "rounded-sm font-medium text-primary underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring";

/**
 * Why a season's titles couldn't be counted, in the server's words, and what to do: open Settings for a
 * missing TMDB key — in a new tab, so a season half made here isn't lost — or try again for anything
 * that might pass next time (a 502 from TMDB or Plex, a dropped connection).
 */
export function SeasonPreviewError({
  error,
  onRetry,
  compact = false,
  titles = "films",
}: {
  error: unknown;
  onRetry: () => void;
  /** One small line, for a list entry or a card; the editor's summary has room for a button. */
  compact?: boolean;
  /** The row's word for what it holds. */
  titles?: string;
}) {
  const message = apiErrorMessage(error, `Couldn’t count the ${titles}. Check Shortlist is running, then try again.`);
  const setup = needsSetup(error);
  const settingsLink = error instanceof ApiError && error.code === ERROR_CODE.tmdbKeyMissing && (
    <Link to="/settings#connections" target="_blank" rel="noreferrer" className={LINK}>
      Open Settings in a new tab
    </Link>
  );

  if (compact) {
    return (
      <p className="text-xs text-muted-foreground">
        {message}{" "}
        {setup ? (
          settingsLink
        ) : (
          <button type="button" onClick={onRetry} className={LINK}>
            Try again
          </button>
        )}
      </p>
    );
  }
  return (
    <div className="space-y-3 text-sm">
      <p role="alert">{message}</p>
      {setup ? (
        <p className="text-muted-foreground">
          {settingsLink}
          {settingsLink && ". "}The count runs again when you come back to this tab.
        </p>
      ) : (
        <Button type="button" variant="outline" size="sm" onClick={onRetry}>
          Try again
        </Button>
      )}
    </div>
  );
}
