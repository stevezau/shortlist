import { Film, Tv } from "lucide-react";
import { type ReactNode, useId } from "react";

import { ArrFilingFields } from "@/components/fields/arr-filing-fields";
import { ShowSeasonsControl } from "@/components/fields/show-seasons-control";
import { SettingsPanel, SettingsSection } from "@/components/settings/section-layout";
import { OverseerrCard } from "@/components/settings/requests/overseerr-card";
import { ANCHOR, PageLink, TurnOnFirst } from "@/components/settings/requests/shared";
import type { ArrForm, RequestsFormState } from "@/components/settings/requests/use-requests-form";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { cn } from "@/lib/utils";

/** One app's where-to-file choices for requests (Radarr for movies, Sonarr for shows). The
 *  connection itself — address + API key — lives in Settings → Connections; this only picks the
 *  quality profile, folder and (Sonarr) how much of a show to take, and only once that app is
 *  connected. */
function ArrCard({
  service,
  title,
  icon,
  form,
  onChange,
  connected,
  onGoToConnections,
}: {
  service: "radarr" | "sonarr";
  title: string;
  icon: ReactNode;
  form: ArrForm;
  onChange: (next: ArrForm) => void;
  /** True once this app's URL + key are SAVED (in Connections), so its profiles/folders can load. */
  connected: boolean;
  onGoToConnections: () => void;
}) {
  return (
    <div className="space-y-4">
      <p className="flex items-center gap-2 font-medium">
        <span className="text-muted-foreground [&>svg]:h-4 [&>svg]:w-4">{icon}</span>
        {title}
      </p>

      {/* Profiles and folders come from the app itself once it's connected — no hunting for ids. */}
      {!connected ? (
        <div className="space-y-2">
          <p className="text-sm text-muted-foreground">
            {title} isn&rsquo;t connected yet. Add its address and API key on
            the {title} card in{" "}
            <strong className="font-medium text-foreground">
              Connections
            </strong>
            , then come back and choose how good a copy to grab and which
            folder to save it in.
          </p>
          <Button variant="outline" size="sm" onClick={onGoToConnections}>
            Go to Connections
          </Button>
        </div>
      ) : (
        <ArrFilingFields
          service={service}
          profileId={form.qualityProfileId}
          rootFolder={form.rootFolder}
          onProfileChange={(qualityProfileId) => onChange({ ...form, qualityProfileId })}
          onFolderChange={(rootFolder) => onChange({ ...form, rootFolder })}
        />
      )}
    </div>
  );
}

/** Download options: where each app (or Overseerr) files a request, how much of a show it takes, and tags. */
export function DownloadsPage({ requests }: { requests: RequestsFormState }) {
  const { form, set, viaSeerr, radarrConnected, sonarrConnected, overseerrConnected, goToConnections } = requests;
  const tagId = useId();
  const autoUserTagId = useId();
  const connected = viaSeerr ? overseerrConnected : radarrConnected || sonarrConnected;

  return (
    <SettingsSection id="request-downloads" title="Download options">
      {!form.enabled ? (
        <TurnOnFirst />
      ) : (
        <SettingsPanel>
          {/* Connecting is on Basics; until then there is nothing to choose here. */}
          {!connected && (
            <p id="request-filing" className={cn("p-4 text-sm text-muted-foreground sm:px-5", ANCHOR)}>
              {viaSeerr
                ? "Connect Overseerr first to choose who requests are made as. "
                : "Connect Radarr or Sonarr first to choose quality and folder. "}
              <PageLink to="requests">Go to Basics</PageLink>
            </p>
          )}
          {viaSeerr && overseerrConnected && (
            <div id="request-filing" className={cn("p-4 sm:px-5", ANCHOR)}>
              <OverseerrCard
                userId={form.overseerrUserId}
                onUserChange={(overseerrUserId) => set({ overseerrUserId })}
              />
            </div>
          )}
          {!viaSeerr && (radarrConnected || sonarrConnected) && (
            <div id="request-filing" className={cn("grid gap-x-8 gap-y-6 p-4 sm:px-5 lg:grid-cols-2", ANCHOR)}>
              <ArrCard
                service="radarr"
                title="Radarr"
                icon={<Film aria-hidden="true" />}
                form={form.radarr}
                onChange={(radarr) => set({ radarr })}
                connected={radarrConnected}
                onGoToConnections={goToConnections}
              />
              <ArrCard
                service="sonarr"
                title="Sonarr"
                icon={<Tv aria-hidden="true" />}
                form={form.sonarr}
                onChange={(sonarr) => set({ sonarr })}
                connected={sonarrConnected}
                onGoToConnections={goToConnections}
              />
            </div>
          )}

          {/* The row editor's rule (`hideShowSeasons`): on the Radarr/Sonarr route there are no seasons to
              choose until Sonarr is set up. */}
          {(viaSeerr || sonarrConnected) && (
            <div id="request-seasons" className={cn("space-y-3 p-4 sm:px-5", ANCHOR)}>
              <p className="font-medium">How much of a show to grab</p>
              <ShowSeasonsControl
                mode={form.sonarrMonitor}
                count={form.seasonCount}
                target={form.target}
                onChange={({ mode, count }) =>
                  set({ sonarrMonitor: mode, seasonCount: count })
                }
              />
            </div>
          )}

          {/* Both tag controls are Arr-only, and hidden rather than disabled on the *seerr route.
              Overseerr's POST /request body carries no tags field at all, so leaving them on
              screen would offer a setting that silently does nothing. The "request as" account on
              the card above is the attribution that replaces them. */}
          {!viaSeerr && (
            <>
              <div id="request-tag" className={cn("space-y-2 p-4 sm:px-5", ANCHOR)}>
                <Label htmlFor={tagId}>Tag added items</Label>
                <Input
                  id={tagId}
                  value={form.tag}
                  onChange={(e) => set({ tag: e.target.value })}
                  placeholder="shortlist"
                  className="max-w-xs"
                />
                <p className="text-sm text-muted-foreground">
                  Every film or show Shortlist requests gets this tag in
                  Radarr/Sonarr, so you can spot or filter what Shortlist added.
                  Leave blank for no tag.
                </p>
              </div>

              <div className="flex items-start justify-between gap-4 p-4 sm:px-5">
                <div className="space-y-1">
                  <Label htmlFor={autoUserTagId}>Also tag by person</Label>
                  <p className="text-sm text-muted-foreground">
                    Adds the name of whoever a title was picked for as a
                    second tag. If you gave a person their own tag, that one
                    is used. Rows can opt in or out in the row editor.
                  </p>
                </div>
                <Switch
                  id={autoUserTagId}
                  checked={form.autoUserTag}
                  onCheckedChange={(on) => set({ autoUserTag: on })}
                  aria-label="Also tag requests with the name of the person they're for"
                />
              </div>
            </>
          )}
        </SettingsPanel>
      )}
    </SettingsSection>
  );
}
