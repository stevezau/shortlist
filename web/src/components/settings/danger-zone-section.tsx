import { Link } from "react-router";

import { Button } from "@/components/ui/button";
import { SettingsPanel } from "@/components/settings/section-layout";

/** Connecting a replacement server, and the full uninstall: the two controls in Settings that can't be undone
 *  there. Each links to its own page with a preview. Pause all users is reversible, so it sits elsewhere. */
export function DangerZoneSection() {
  return (
    <section id="danger" aria-labelledby="danger-heading" className="scroll-mt-32 space-y-3 md:scroll-mt-8">
      <h2 id="danger-heading" className="text-lg font-semibold tracking-tight text-destructive-text">
        Danger zone
      </h2>
      <SettingsPanel className="border-destructive/40">
        <div className="border-b px-4 py-4 sm:px-5">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <p className="font-medium">Connect a replacement Plex server</p>
              <p className="text-sm text-muted-foreground">
                For when you reinstalled or replaced Plex. Keeps your rows, people, settings and watch history.
              </p>
            </div>
            <Button asChild variant="outline">
              <Link to="/settings/replace-server">Connect a replacement…</Link>
            </Button>
          </div>
        </div>
        <div className="px-4 py-4 sm:px-5">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <p className="font-medium">Full uninstall</p>
              <p className="text-sm text-muted-foreground">
                Removes Shortlist from Plex. It deletes every Shortlist
                collection and label, puts everyone’s share settings back the
                way they were, and turns off every row so nothing rebuilds.
                <br />
                Opens its own page with a preview and a live log of each step.
              </p>
            </div>
            <Button asChild variant="destructive">
              <Link to="/settings/uninstall">Uninstall Shortlist…</Link>
            </Button>
          </div>
        </div>
      </SettingsPanel>
    </section>
  );
}
