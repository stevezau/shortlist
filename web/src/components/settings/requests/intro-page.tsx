import { ArrowDown } from "lucide-react";
import type { ReactNode } from "react";
import { Link, useLocation, useNavigate } from "react-router";

import { SettingsPanel, SettingsSection } from "@/components/settings/section-layout";
import { Button } from "@/components/ui/button";
import { emailsRequests } from "@/lib/request-emails";
import { WATCHLIST_MODES } from "@/lib/requests/watchlist-modes";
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

interface Feature {
  name: string;
  /** Left out while unknown. */
  state?: string;
  line: string;
  anchor: string;
  on: boolean;
}

/** How requests work: the three steps, then what can be switched on and where. */
export function IntroPage({
  settings,
  findOn,
  trailerRowOn,
  read,
  onRead,
  onDone,
}: {
  settings: Settings;
  findOn: boolean;
  /** Undefined while the rows are being read. */
  trailerRowOn: boolean | undefined;
  read: boolean;
  onRead: () => void;
  /** The primary button: dismiss, and go to Basics. */
  onDone: () => void;
}) {
  const { search } = useLocation();
  const navigate = useNavigate();
  const mode =
    WATCHLIST_MODES.find((entry) => entry.value === settings["requests.watchlist_mode"]) ?? WATCHLIST_MODES[0]!;
  const watching = findOn && mode.value !== "off";
  const emailOn = settings["email.enabled"] === true || emailsRequests(settings);
  const onOff = (on: boolean) => (on ? "On" : "Off");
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
      // Nothing is read while Find missing titles is off, and its question is hidden until then.
      state: watching ? mode.label : "Off",
      line: "People ask by adding a title to their Plex Watchlist.",
      anchor: findOn ? "watchlist-requests" : "requests",
      on: watching,
    },
    {
      name: "Email",
      state: onOff(emailOn),
      line: "Sends people a few titles they’d like, and tells them about their requests.",
      anchor: "email",
      on: emailOn,
    },
    {
      name: "Row in Plex",
      state: trailerRowOn === undefined ? undefined : onOff(trailerRowOn),
      line: "Shows people titles you don’t have, as short clips that say how to ask.",
      anchor: "trailers",
      on: trailerRowOn === true,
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
          <Step number={1} title="A title is wanted">
            <div className="grid gap-3 sm:grid-cols-2">
              <Box title="Shortlist finds it">Each run looks for titles people would like that you don’t have.</Box>
              <Box title="Someone asks for it">
                They add it to their Plex Watchlist. An email or a row in Plex can give them ideas.
              </Box>
            </div>
          </Step>
          <Step number={2} title="You decide">
            <Box title="Wait for your OK, or go straight through">
              Choose for titles Shortlist finds, and for titles people ask for. The ones that wait are on the{" "}
              <Link to="/requests" className="text-foreground underline underline-offset-4">
                Requests page
              </Link>
              .
            </Box>
          </Step>
          <Step number={3} title="It downloads" last>
            <Box title="Radarr, Sonarr or Overseerr gets it">It shows up in Plex once it has downloaded.</Box>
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
