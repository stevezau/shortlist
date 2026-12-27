import { ChevronRight } from "lucide-react";
import { Link } from "react-router";

/** What happens to a title once somebody says yes to it, by "Send Watchlist titles". */
const THEN: Record<string, string> = {
  wait: "It waits for you on the Requests page. Press Send there to approve it.",
  send_suggested: "It is requested without asking you, up to a weekly limit for each person.",
  send_all: "It is requested without asking you, up to a weekly limit for each person.",
};

/** The whole idea in four steps, for someone who has never seen it. Open until the email is on. */
export function EmailHowItWorks({ mode, open }: { mode: string; open: boolean }) {
  return (
    <details open={open} className="group rounded-xl border bg-card p-4 sm:px-6">
      <summary className="flex w-fit cursor-pointer list-none items-center gap-1.5 rounded-sm text-sm font-medium focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring [&::-webkit-details-marker]:hidden">
        <ChevronRight
          aria-hidden="true"
          className="h-4 w-4 shrink-0 transition-transform group-open:rotate-90 motion-reduce:transition-none"
        />
        How it works
      </summary>
      <ol className="mt-3 max-w-prose list-decimal space-y-2 pl-5 text-sm text-muted-foreground">
        <li>Shortlist finds films and shows each person would like that your server doesn’t have.</li>
        <li>
          They get an email with a few of them. A{" "}
          <Link to="/settings/requests#trailers" className="text-foreground underline underline-offset-4">
            trailer row
          </Link>{" "}
          can show them inside Plex too.
        </li>
        <li>To say yes, they press Open in Plex and add the title to their Plex Watchlist.</li>
        <li>
          {THEN[mode] ?? "You choose: it waits for your OK on the Requests page, or it is requested without asking you."}{" "}
          <Link to="/settings/requests#requests" className="text-foreground underline underline-offset-4">
            Change this
          </Link>
        </li>
      </ol>
    </details>
  );
}
