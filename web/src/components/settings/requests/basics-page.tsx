import { useState } from "react";

import { Segmented } from "@/components/fields/segmented";
import { SettingsPanel, SettingsSection } from "@/components/settings/section-layout";
import { ConnectBox, PageLink } from "@/components/settings/requests/shared";
import type { RequestsFormState, RequestTarget } from "@/components/settings/requests/use-requests-form";
import type { WatchlistFormState } from "@/components/settings/requests/use-watchlist-form";
import { WatchlistSection } from "@/components/settings/watchlist-section";
import { SwitchOnRequests } from "@/components/switch-on-requests";
import { Switch } from "@/components/ui/switch";
import type { Settings } from "@/lib/types";

const APPROVAL = [
  { autoSend: false, label: "Wait for my OK" },
  { autoSend: true, label: "Request the strongest ones, and ask me about the rest" },
];

/** Question 1: the route, how to connect it, and whether it can send yet. */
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

/** Question 2: whether the strongest titles go out without asking. */
function Approval({ requests }: { requests: RequestsFormState }) {
  const { form, set, flow } = requests;
  return (
    <div className="space-y-3 p-4 sm:px-5">
      <fieldset className="space-y-2">
        <legend className="mb-2 text-sm font-medium">When Shortlist finds a title</legend>
        {APPROVAL.map((choice) => (
          <label
            key={choice.label}
            className="flex cursor-pointer items-start gap-3 rounded-md border px-3 py-2.5 text-sm has-[:checked]:border-primary"
          >
            <input
              type="radio"
              name="requests-auto-send"
              checked={form.autoSend === choice.autoSend}
              onChange={() => set({ autoSend: choice.autoSend })}
              className="mt-0.5 h-4 w-4 shrink-0 accent-primary"
            />
            <span className="font-medium">{choice.label}</span>
          </label>
        ))}
      </fieldset>
      {/* The live answer to "what happens tonight?", instead of three settings the reader has to combine in
          their head: see lib/request-flow.ts. */}
      <p className="text-sm text-muted-foreground">{flow.summary}</p>
      {/* Named, never blocked: approving twice is a legitimate choice, just almost never a deliberate one. */}
      {flow.doubleApproval && (
        <p className="rounded-md border border-primary/40 bg-primary/5 p-3 text-sm text-muted-foreground">
          {flow.doubleApproval}
        </p>
      )}
      {form.autoSend && (
        <p className="text-sm">
          <PageLink to="request-titles">Change what counts as strongest</PageLink>
        </p>
      )}
    </div>
  );
}

/** Basics: the switch, then where requests go, what happens to a find, and what a Watchlist add does. */
export function BasicsPage({
  settings,
  requests,
  watchlist,
}: {
  settings: Settings;
  requests: RequestsFormState;
  watchlist: WatchlistFormState;
}) {
  const { form, set, viaSeerr } = requests;
  // Turning requests on asks first who approves, and saves nothing until they answer.
  // A saved Watchlist choice starts working again with the switch, so it is on screen while the question is asked.
  const [asking, setAsking] = useState<{ watchlist: boolean } | null>(null);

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
              checked={form.enabled || asking !== null}
              onCheckedChange={(on) => {
                const saved = String(settings["requests.watchlist_mode"] ?? "off") !== "off";
                setAsking(on && !form.enabled ? { watchlist: saved } : null);
                if (!on && form.enabled) set({ enabled: false });
              }}
              aria-label="Find missing titles"
            />
          </div>
          {asking && !form.enabled && (
            <SwitchOnRequests
              viaSeerr={viaSeerr}
              maxPerRun={form.maxPerRun}
              wantedBy={form.autoMinDemand}
              onCancel={() => setAsking(null)}
              onSwitchOn={(autoSend) => {
                setAsking(null);
                set({ enabled: true, autoSend });
              }}
            />
          )}
        </div>
        {form.enabled && (
          <>
            <RouteQuestion requests={requests} />
            <Approval requests={requests} />
          </>
        )}
        {(form.enabled || asking?.watchlist) && <WatchlistSection watchlist={watchlist} />}
      </SettingsPanel>
    </SettingsSection>
  );
}
