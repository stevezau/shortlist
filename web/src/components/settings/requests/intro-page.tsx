import { ArrowDown } from "lucide-react";
import type { ReactNode } from "react";
import { Link, useLocation, useNavigate } from "react-router";

import { SettingsPanel, SettingsSection } from "@/components/settings/section-layout";
import { PageLink } from "@/components/settings/requests/shared";
import type { RequestsFormState } from "@/components/settings/requests/use-requests-form";
import type { WatchlistFormState } from "@/components/settings/requests/use-watchlist-form";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { useCollections } from "@/lib/queries";
import { emailsRequests } from "@/lib/request-emails";
import { sendsAsks } from "@/lib/requests/watchlist-modes";
import { askedLine, rowsThatSend, sendingRowsLine, strongestLine } from "@/lib/requests/without-asking";
import type { Settings } from "@/lib/types";

function Step({ number, title, last = false, children }: { number: number; title: string; last?: boolean; children: ReactNode }) {
  return (
    <li>
      <h3 className="mb-2 flex items-center gap-2 text-sm font-semibold">
        <span
          aria-hidden="true"
          className="grid size-6 shrink-0 place-items-center rounded-full bg-primary text-xs font-bold text-primary-foreground"
        >
          {number}
        </span>
        {title}
      </h3>
      {children}
      {!last && <ArrowDown aria-hidden="true" className="mx-auto my-1.5 size-5 text-primary" />}
    </li>
  );
}

function Box({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="rounded-lg border bg-card px-4 py-3 text-sm">
      <p className="font-medium">{title}</p>
      <p className="text-muted-foreground">{children}</p>
    </div>
  );
}

/** One way a title gets downloaded, and how that stands on this server. */
function Way({ title, state, children }: { title: string; state: "Always" | "On" | "Off"; children: ReactNode }) {
  return (
    <li className="flex items-start justify-between gap-4 px-4 py-3 text-sm">
      <div className="min-w-0">
        <p className="font-medium">{title}</p>
        <p className="text-muted-foreground">{children}</p>
      </div>
      <Badge variant={state === "Off" ? "outline" : "success"} className="shrink-0">
        {state}
      </Badge>
    </li>
  );
}

const onOff = (on: boolean) => (on ? "On" : "Off");

interface Feature {
  name: string;
  /** Left out while unknown. */
  state?: string;
  line: string;
  anchor: string;
  on: boolean;
}

/** How requests work: how a title gets from a row to Plex on this server, then what can be switched on and where. */
export function IntroPage({
  settings,
  requests,
  watchlist,
  trailerRowOn,
  read,
  onRead,
  onDone,
}: {
  settings: Settings;
  requests: RequestsFormState;
  watchlist: WatchlistFormState;
  /** Undefined while the rows are being read. */
  trailerRowOn: boolean | undefined;
  read: boolean;
  onRead: () => void;
  /** The primary button: dismiss, and go to Basics. */
  onDone: () => void;
}) {
  const { search } = useLocation();
  const navigate = useNavigate();
  const { form, ratingLabel, viaSeerr } = requests;
  const findOn = form.enabled;
  // Nothing is read while Find missing titles is off, and its switch is hidden until then.
  const asks = findOn ? watchlist.form.mode : "off";
  const watching = asks !== "off";
  const sendingRows = rowsThatSend(useCollections().data ?? [], form.autoSend);
  const emailOn = settings["email.enabled"] === true || emailsRequests(settings);
    const features: Feature[] = [
    {
      name: "Find missing titles",
      state: onOff(findOn),
      line: `Looks for titles you don’t have.${findOn ? "" : " Turn this on first."}`,
      anchor: "requests",
      on: findOn,
    },
    {
      name: "Watchlist requests",
      state: onOff(watching),
      line: "People ask by adding a title to their Plex Watchlist.",
      anchor: findOn ? "watchlist-requests" : "requests",
      on: watching,
    },
    {
      name: "Titles to ask for",
      state: trailerRowOn === undefined ? undefined : onOff(trailerRowOn),
      line: "A row in Plex that shows each person titles you don’t have, as short clips that say how to ask.",
      anchor: "trailers",
      on: trailerRowOn === true,
    },
    {
      name: "Email",
      state: onOff(emailOn),
      line: "Sends people a few titles they’d like, and tells them about their requests.",
      anchor: "email",
      on: emailOn,
    },
  ];

  return (
    <SettingsSection
      id="how-it-works"
      title="How requests work"
      description="Requests get films and shows your server doesn’t have yet."
    >
      <div className="space-y-6">
        <ol className="list-none">
          <Step number={1} title="Your rows find titles you don’t have">
            <Box title="Each time a row runs">
              It looks for titles each person would like. It notes the ones your server doesn’t have.
            </Box>
          </Step>
          <Step number={2} title="They go on the Requests page">
            <div className="grid gap-3 sm:grid-cols-2">
              <Box title="When enough people would like one">
                <PageLink to="request-titles">Your rules</PageLink> say how many people, and how well it must be rated.
              </Box>
              <Box title="When someone is shown one">
                The Titles to ask for row and the picks email show each person a few of the titles found for them.
              </Box>
            </div>
            {(asks === "wait" || asks === "send_suggested") && (
              <p className="mt-2 text-sm text-muted-foreground">
                A title someone finds on their own and adds to their Plex Watchlist goes there too.
              </p>
            )}
          </Step>
          <Step number={3} title="A title downloads" last>
            <ul aria-label="When a title downloads" className="divide-y rounded-lg border bg-card">
              <Way title="When you press Send" state="Always">
                On the{" "}
                <Link to="/requests" className="text-foreground underline underline-offset-4">
                  Requests page
                </Link>
                .
              </Way>
              <Way title="When someone adds it to their Plex Watchlist" state={onOff(sendsAsks(asks))}>
                {askedLine(asks, watchlist.form.weekly)}
              </Way>
              <Way title="On its own, when nobody asked for it" state={onOff(findOn && (form.autoSend || sendingRows > 0))}>
                {findOn && form.autoSend
                  ? strongestLine(form, ratingLabel)
                  : findOn && sendingRows > 0
                    ? sendingRowsLine(sendingRows)
                    : "You can turn this on for titles many people would like that are rated highly. For now they wait for you."}
              </Way>
            </ul>
            <p className="mt-2 text-sm text-muted-foreground">
              {viaSeerr ? "Overseerr" : "Radarr or Sonarr"} gets it, and it shows up in Plex once it has downloaded.{" "}
              <PageLink to="requests">Change what downloads without asking you</PageLink>
            </p>
          </Step>
        </ol>
        <div className="space-y-2">
          <h3 className="text-sm font-semibold">What you can turn on</h3>
          <SettingsPanel>
            {features.map((feature) => (
              <div key={feature.name} className="flex items-center justify-between gap-4 px-4 py-3 sm:px-5">
                <div className="min-w-0 text-sm">
                  <p>
                    <span className="font-medium">{feature.name}</span>{" "}
                    {feature.state && <span className="text-muted-foreground">{feature.state}</span>}
                  </p>
                  <p className="text-muted-foreground">{feature.line}</p>
                </div>
                <Button
                  variant="outline"
                  size="sm"
                  className="shrink-0"
                  aria-label={`${feature.on ? "Change" : "Set up"} ${feature.name}`}
                  onClick={() => {
                    if (!feature.on) onRead();
                    void navigate({ search, hash: `#${feature.anchor}` });
                  }}
                >
                  {feature.on ? "Change" : "Set up"}
                </Button>
              </div>
            ))}
          </SettingsPanel>
        </div>
        {!read && <Button onClick={onDone}>Got it, start with Basics</Button>}
      </div>
    </SettingsSection>
  );
}
