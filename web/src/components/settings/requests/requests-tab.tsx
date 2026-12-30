import { type ReactNode, useLayoutEffect, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router";

import { SaveStatus } from "@/components/save-status";
import { EmailSection } from "@/components/settings/email-section";
import { BasicsPage } from "@/components/settings/requests/basics-page";
import { DownloadsPage } from "@/components/settings/requests/downloads-page";
import { IntroPage } from "@/components/settings/requests/intro-page";
import { saveIntroRead, wasIntroRead } from "@/components/settings/requests/intro-read";
import { TitlesPage } from "@/components/settings/requests/titles-page";
import { useRequestsForm } from "@/components/settings/requests/use-requests-form";
import { useWatchlistForm } from "@/components/settings/requests/use-watchlist-form";
import { WithMenu } from "@/components/settings/section-layout";
import { REQUEST_PAGES, resolveSettingsAnchor, type RequestPage } from "@/components/settings/sections";
import { TrailersSection } from "@/components/settings/trailers-section";
import { useTrailerStatus } from "@/lib/queries";
import type { Settings } from "@/lib/types";

/** The pages the autosave forms are on; their save readout shows on these. */
const FORM_PAGES: RequestPage[] = ["requests", "request-titles", "request-downloads"];

/**
 * The Requests tab: a menu, and one page at a time, chosen by the hash. Every page stays mounted, so an unsaved
 * email draft and the autosave form survive a move between them.
 */
export function RequestsTab({ settings }: { settings: Settings }) {
  const { pathname, hash, search } = useLocation();
  const navigate = useNavigate();
  const requests = useRequestsForm(settings);
  const watchlist = useWatchlistForm(settings);
  const [introRead, setIntroRead] = useState(wasIntroRead);
  const page = resolveSettingsAnchor(hash.slice(1))?.page ?? (introRead ? "requests" : "how-it-works");
  // Read only while this tab is showing, as every tab stays mounted.
  const trailers = useTrailerStatus(pathname.startsWith("/settings/requests"));
  const trailerRowOn = trailers.data === undefined ? undefined : trailers.data.rows > 0;
  const notes: Partial<Record<RequestPage, string>> = {
    email: settings["email.enabled"] === true ? "On" : "Off",
    trailers: trailerRowOn === undefined ? undefined : trailerRowOn ? "On" : "Off",
  };

  const read = () => {
    setIntroRead(true);
    saveIntroRead();
  };
  // A control that hides its own page would leave the keyboard nowhere, so it carries on from the title of the page
  // that opens. The menu and the phone select sit outside the pages and keep their focus. A layout effect, to read
  // the focus before the browser drops it.
  const shownPage = useRef(page);
  // Set by the intro's button, which is gone before its page is.
  const carryFocus = useRef(false);
  useLayoutEffect(() => {
    const left = shownPage.current;
    shownPage.current = page;
    if (left === page || !pathname.startsWith("/settings/requests")) return;
    const held = document.querySelector(`[data-requests-page="${left}"]`)?.contains(document.activeElement);
    if (!held && !carryFocus.current) return;
    carryFocus.current = false;
    // The scroll to the anchor is `SettingsTabs`' job.
    document.getElementById(`${page}-title`)?.focus({ preventScroll: true });
  }, [page, pathname]);

  const pages: Record<RequestPage, ReactNode> = {
    "how-it-works": (
      <IntroPage
        settings={settings}
        findOn={requests.form.enabled}
        trailerRowOn={trailerRowOn}
        read={introRead}
        onRead={read}
        onDone={() => {
          carryFocus.current = true;
          read();
          void navigate({ search, hash: "#requests" });
        }}
      />
    ),
    requests: <BasicsPage settings={settings} requests={requests} watchlist={watchlist} />,
    "request-titles": <TitlesPage requests={requests} />,
    "request-downloads": <DownloadsPage requests={requests} />,
    email: <EmailSection settings={settings} />,
    trailers: <TrailersSection settings={settings} />,
  };
  // One line for both forms. A failure shows wherever the owner has moved to: it is the only way to retry it.
  const saves = [requests.save, watchlist.save];
  const failed = saves.filter((save) => save.isError);
  const busy = saves.some((save) => save.isPending);
  const saved = saves.some((save) => save.saved);
  const shown = failed.length > 0 ? failed : FORM_PAGES.includes(page) && (busy || saved) ? [requests.save] : [];

  return (
    <WithMenu
      tab="requests"
      label="Requests pages"
      prefix="Page:"
      sections={REQUEST_PAGES.map((entry) => ({ ...entry, note: notes[entry.id] }))}
      active={page}
    >
      {shown.length > 0 && (
        <div className="sticky top-36 z-10 bg-background/95 py-1 md:top-6">
          {shown.map((save, index) => (
            <SaveStatus
              key={index}
              isPending={failed.length === 0 && busy}
              isError={save.isError}
              error={save.error}
              saved={failed.length === 0 && saved}
              onRetry={save.retry}
            />
          ))}
        </div>
      )}
      {REQUEST_PAGES.map(({ id }) => (
        <div key={id} hidden={page !== id} data-requests-page={id}>
          {pages[id]}
        </div>
      ))}
    </WithMenu>
  );
}
