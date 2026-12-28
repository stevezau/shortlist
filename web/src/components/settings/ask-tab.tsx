import { ChevronRight } from "lucide-react";
import { Link } from "react-router";

import { EmailSection } from "@/components/settings/email-section";
import { SectionsWithJumps } from "@/components/settings/section-layout";
import { ASK_SECTIONS } from "@/components/settings/sections";
import { TrailersSection } from "@/components/settings/trailers-section";
import { WatchlistSection } from "@/components/settings/watchlist-section";
import { Button } from "@/components/ui/button";
import type { Settings } from "@/lib/types";

/** What happens to a title once somebody asks for it, by `requests.watchlist_mode`. */
const THEN: Record<string, string> = {
  wait: "It waits for you on the Requests page. Press Send there to approve it.",
  send_suggested: "Shortlist requests it without asking you, up to a weekly limit for each person.",
  send_all: "Shortlist requests it without asking you, up to a weekly limit for each person.",
};

/** The whole idea in order, for someone who has never seen it. Open until it is in use. */
function HowItWorks({ mode }: { mode: string }) {
  return (
    <details open={mode === "off"} className="group rounded-lg border bg-card p-4 sm:px-5">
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
          They see a few of them in an email, in a row in Plex, or both. The email can also hold titles that are ready to
          watch.
        </li>
        <li>To ask for one, they add it to their Plex Watchlist. The email can open Overseerr instead.</li>
        <li>{THEN[mode] ?? "You choose: it waits for your OK, or Shortlist requests it straight away."}</li>
        <li>Radarr, Sonarr or Overseerr looks for it. If it’s found, it downloads and shows up in Plex.</li>
      </ol>
    </details>
  );
}

/** Requests from people: how they ask (their Watchlist) first, then the two ways of showing them what they could ask for: by email and in Plex. */
export function AskTab({ settings }: { settings: Settings }) {
  const findOn = settings["requests.enabled"] === true;
  const mode = findOn ? String(settings["requests.watchlist_mode"] ?? "off") : "off";
  return (
    <SectionsWithJumps tab="ask" label="Requests from people sections" sections={ASK_SECTIONS}>
      <div className="space-y-4">
        <p className="max-w-prose text-sm text-muted-foreground">
          Everyone on your server can ask for films and shows you don’t have. They ask from their Plex Watchlist, an
          email or a row in Plex, and you choose what happens next.
        </p>
        {!findOn && (
          <div className="space-y-2 rounded-lg border border-primary/40 bg-primary/5 p-4">
            <p className="text-sm font-medium">Turn on Find missing titles first</p>
            <p className="text-sm text-muted-foreground">
              It looks for films and shows you don’t have, and sends requests to Radarr, Sonarr or Overseerr. Without
              it, the only thing here that works is an email of titles ready to watch.
            </p>
            <Button asChild variant="outline" size="sm">
              <Link to="/settings/requests#requests">Go to Requests</Link>
            </Button>
          </div>
        )}
        <HowItWorks mode={mode} />
      </div>
      <WatchlistSection settings={settings} />
      <EmailSection settings={settings} />
      <TrailersSection settings={settings} />
    </SectionsWithJumps>
  );
}
