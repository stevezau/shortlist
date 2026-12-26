import { RequestsSettings } from "@/components/requests-settings";
import { SettingsSection } from "@/components/settings/section-layout";
import type { Settings } from "@/lib/types";

/** Requests: auto-fill missing picks via Radarr/Sonarr or Overseerr. The panel owns its form and save readout. */
export function RequestsSection({ settings }: { settings: Settings }) {
  return (
    <SettingsSection id="requests" title="Requests">
      <RequestsSettings settings={settings} />
    </SettingsSection>
  );
}
