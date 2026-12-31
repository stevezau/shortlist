import { useState } from "react";

import { Segmented } from "@/components/fields/segmented";
import { SettingsPanel, SettingsSection } from "@/components/settings/section-layout";
import { ConnectBox, PageLink } from "@/components/settings/requests/shared";
import type { RequestsFormState, RequestTarget } from "@/components/settings/requests/use-requests-form";
import type { WatchlistFormState } from "@/components/settings/requests/use-watchlist-form";
import { WatchlistSection } from "@/components/settings/watchlist-section";
import { WithoutAsking } from "@/components/settings/requests/without-asking";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";

/** The route, how to connect it, and whether it can send yet. */
function RouteQuestion({ requests }: { requests: RequestsFormState }) {
  const { form, set, viaSeerr, radarrConnected, sonarrConnected, overseerrConnected } = requests;
  const connected = viaSeerr ? overseerrConnected : radarrConnected || sonarrConnected;
  // The server skips an app with no quality profile or folder, so nothing reaches it.
  const unfiled = viaSeerr
    ? []
    : [
        radarrConnected && (!form.radarr.qualityProfileId || !form.radarr.rootFolder.trim()) && "Radarr",
        sonarrConnected && (!form.sonarr.qualityProfileId || !form.sonarr.rootFolder.trim()) && "Sonarr",
      ].filter(Boolean);

  return (
    <div className="space-y-3 p-4 sm:px-5">
      <div className="space-y-2">
        <Segmented<RequestTarget>
          legend="Where do requests go?"
          value={form.target}
          onChange={(target) => set({ target })}
          options={[
            { value: "arr", label: "Radarr & Sonarr" },
            { value: "overseerr", label: "Overseerr / Jellyseerr" },
          ]}
        />
        <p className="text-sm text-muted-foreground">
          {viaSeerr
            ? "Shortlist files the request in Overseerr. Overseerr picks quality and folder and handles approval, so requests appear next to your users’ own."
            : "Shortlist adds the title to Radarr or Sonarr itself, using the quality and folder you pick under Download options."}
        </p>
      </div>
      <ConnectBox requests={requests} />
      {connected &&
        (unfiled.length > 0 ? (
          <p className="text-sm text-warning">
            Nothing is sent to {unfiled.join(" or ")} until you choose a quality and folder.{" "}
            <PageLink to="request-filing">Choose them under Download options</PageLink>
          </p>
        ) : (
          <p className="text-sm text-muted-foreground">
            {viaSeerr
              ? "Who requests are made as, and how much of a show, are under "
              : "Quality, folder, seasons and tags are under "}
            <PageLink to="request-downloads">Download options</PageLink>.
          </p>
        ))}
    </div>
  );
}

/** Basics: the switch, where requests go, whether people can ask, and what goes without the owner. */
export function BasicsPage({ requests, watchlist }: { requests: RequestsFormState; watchlist: WatchlistFormState }) {
  const { form, set } = requests;
  // Turning requests on asks first what may go out alone, and saves nothing until the owner answers.
  const [asking, setAsking] = useState(false);
  const [autoSend, setAutoSend] = useState(false);
  const [asks, setAsks] = useState<Partial<WatchlistFormState["form"]>>({});
  const deciding = asking && !form.enabled;

  return (
    <SettingsSection id="requests" title="Basics">
      <SettingsPanel>
        <div className="space-y-4 p-4 sm:px-5">
          <div className="flex items-start justify-between gap-4">
            <div className="space-y-1">
              <p className="font-medium">Find missing titles</p>
              <p className="text-sm text-muted-foreground">
                Looks for films and shows people would like that your server doesn’t have.
                {!form.enabled && " While this is off, nothing is requested."}
              </p>
            </div>
            <Switch
              checked={form.enabled || asking}
              onCheckedChange={(on) => {
                setAsking(on && !form.enabled);
                setAutoSend(false);
                setAsks({});
                if (!on && form.enabled) set({ enabled: false });
              }}
              aria-label="Find missing titles"
            />
          </div>
          {deciding && (
            <div className="space-y-4 border-t pt-4">
              <WithoutAsking
                requests={requests}
                watchlist={{ form: { ...watchlist.form, ...asks }, set: (next) => setAsks({ ...asks, ...next }) }}
                autoSend={autoSend}
                onAutoSend={setAutoSend}
              />
              <div className="flex justify-end gap-2">
                <Button variant="ghost" onClick={() => setAsking(false)}>
                  Cancel
                </Button>
                <Button
                  onClick={() => {
                    setAsking(false);
                    if (Object.keys(asks).length > 0) watchlist.set(asks);
                    set({ enabled: true, autoSend });
                  }}
                >
                  Switch on requests
                </Button>
              </div>
            </div>
          )}
        </div>
        {form.enabled && (
          <>
            <RouteQuestion requests={requests} />
            <WatchlistSection watchlist={watchlist} />
            <div className="p-4 sm:px-5">
              <WithoutAsking
                requests={requests}
                watchlist={watchlist}
                autoSend={form.autoSend}
                onAutoSend={(next) => set({ autoSend: next })}
              >
                {form.autoSend && <PageLink to="request-titles">Change what counts as strongest</PageLink>}
              </WithoutAsking>
            </div>
          </>
        )}
      </SettingsPanel>
    </SettingsSection>
  );
}
