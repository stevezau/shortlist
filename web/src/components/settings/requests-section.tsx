import { Link } from "react-router";

import { RequestsSettings } from "@/components/requests-settings";
import { SettingsSection } from "@/components/settings/section-layout";
import type { Settings } from "@/lib/types";

/** Requests: auto-fill missing picks via Radarr/Sonarr or Overseerr. The panel owns its form and save readout. */
export function RequestsSection({ settings }: { settings: Settings }) {
  return (
    <SettingsSection id="requests" title="Requests">
      <p className="max-w-prose text-sm text-muted-foreground">
        This is where missing titles are found and sent to Radarr, Sonarr or Overseerr. What people ask for is set
        under{" "}
        <Link to="/settings/ask#watchlist-requests" className="text-foreground underline underline-offset-4">
          Requests from people
        </Link>
        .
      </p>
      <RequestsSettings settings={settings} />
    </SettingsSection>
  );
}
