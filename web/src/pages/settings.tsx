import { Bot } from "lucide-react";
import { Link } from "react-router";

import { PageHeader } from "@/components/page-header";
import { QueryBoundary } from "@/components/query-boundary";
import { AdvancedSection } from "@/components/settings/advanced-section";
import { ApiAccessCard } from "@/components/settings/api-access-card";
import { AssistantAccessCard } from "@/components/settings/assistant-access-card";
import { ConnectionsSection } from "@/components/settings/connections-section";
import { DangerZoneSection } from "@/components/settings/danger-zone-section";
import { DefaultsSection } from "@/components/settings/defaults-section";
import { EmailSection } from "@/components/settings/email-section";
import { RecommendationsSection } from "@/components/settings/recommendations-section";
import { RequestsSection } from "@/components/settings/requests-section";
import { RowPlacementSection } from "@/components/settings/row-placement-section";
import { SaveBar, SaveBarProvider } from "@/components/settings/save-bar";
import { SectionsWithJumps, SettingsTabs } from "@/components/settings/section-layout";
import { TrailersSection } from "@/components/settings/trailers-section";
import { DEFAULTS_SECTIONS } from "@/components/settings/sections";
import { SettingsSearch } from "@/components/settings/settings-search";
import { SingleSignOnCard } from "@/components/settings/single-sign-on-card";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { useSettings } from "@/lib/queries";
import type { Settings } from "@/lib/types";

/** Defaults: what every new row starts from. Each section saves itself; one readout reports all of them. */
function DefaultsTab({ settings }: { settings: Settings }) {
  return (
    <SaveBarProvider>
      <SectionsWithJumps tab="defaults" label="Defaults sections" sections={DEFAULTS_SECTIONS}>
        <RecommendationsSection settings={settings} />
        <DefaultsSection settings={settings} />
        <RowPlacementSection settings={settings} />
      </SectionsWithJumps>
      <SaveBar />
    </SaveBarProvider>
  );
}

/** System: how Shortlist runs, single sign-on, the API token, and the danger zone. Only the first saves itself, so
 *  the save readout stays with it: the sections below have their own buttons. */
function SystemTab({ settings }: { settings: Settings }) {
  return (
    <div className="space-y-10">
      <SaveBarProvider>
        <div>
          <div className="space-y-10">
            <AdvancedSection settings={settings} />
          </div>
          <SaveBar />
        </div>
      </SaveBarProvider>
      <SingleSignOnCard />
      <ApiAccessCard />
      <AssistantAccessCard />
      <DangerZoneSection />
    </div>
  );
}

/**
 * Settings: five tabs at `/settings/connections`, `/settings/defaults`, `/settings/requests`,
 * `/settings/email` and `/settings/system`.
 * `/settings` and single-page `/settings#section` links land on the tab that section lives on (see
 * `SettingsTabs`).
 */
export function SettingsPage() {
  const settingsQuery = useSettings();

  return (
    <div>
      <PageHeader
        title="Settings"
        actions={<>
          <Button asChild variant="outline"><Link to="/assistant-access"><Bot aria-hidden="true" /> AI assistants</Link></Button>
          <SettingsSearch />
        </>}
      />

      <QueryBoundary query={settingsQuery} skeleton={<Skeleton className="h-96 w-full" />}>
        {(settings) => (
          <SettingsTabs
            content={{
              connections: <ConnectionsSection settings={settings} />,
              defaults: <DefaultsTab settings={settings} />,
              requests: (
                <div className="space-y-10">
                  <RequestsSection settings={settings} />
                  <TrailersSection settings={settings} />
                </div>
              ),
              email: <EmailSection settings={settings} />,
              system: <SystemTab settings={settings} />,
            }}
          />
        )}
      </QueryBoundary>
    </div>
  );
}
