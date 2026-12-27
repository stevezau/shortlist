import { useCallback, useState } from "react";

import { Bot } from "lucide-react";
import { Link } from "react-router";

import { PageHeader } from "@/components/page-header";
import { QueryBoundary } from "@/components/query-boundary";
import { DiscardDialog } from "@/components/rows/editor/discard-dialog";
import { useLeaveGuard } from "@/components/rows/editor/use-leave-guard";
import { AdvancedSection } from "@/components/settings/advanced-section";
import { ApiAccessCard } from "@/components/settings/api-access-card";
import { AssistantAccessCard } from "@/components/settings/assistant-access-card";
import { ConnectionsSection } from "@/components/settings/connections-section";
import { DangerZoneSection } from "@/components/settings/danger-zone-section";
import { DefaultsSection } from "@/components/settings/defaults-section";
import { AskTab } from "@/components/settings/ask-tab";
import { RecommendationsSection } from "@/components/settings/recommendations-section";
import { RequestsSection } from "@/components/settings/requests-section";
import { RowPlacementSection } from "@/components/settings/row-placement-section";
import { SaveBar, SaveBarProvider } from "@/components/settings/save-bar";
import { SectionsWithJumps, SettingsTabs } from "@/components/settings/section-layout";
import { DEFAULTS_SECTIONS } from "@/components/settings/sections";
import { SettingsSearch } from "@/components/settings/settings-search";
import { SingleSignOnCard } from "@/components/settings/single-sign-on-card";
import { UnsavedContext } from "@/components/settings/unsaved";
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

/** The tabs are one mounted page, so moving between them loses nothing. These two are pages of their own. */
function staysOnSettings(_from: string, to: string) {
  return /^\/settings(\/|$)/.test(to) && !/^\/settings\/(uninstall|replace-server)/.test(to);
}

function LeaveGuard() {
  const guard = useLeaveGuard(true, staysOnSettings);
  return (
    <DiscardDialog
      open={guard.held}
      title="Leave without saving?"
      description="Your unsaved changes in Settings will be lost."
      confirmLabel="Leave"
      onKeep={guard.stay}
      onConfirm={guard.leave}
    />
  );
}

/**
 * Settings: five tabs at `/settings/connections`, `/settings/defaults`, `/settings/requests`,
 * `/settings/ask` and `/settings/system`.
 * `/settings` and single-page `/settings#section` links land on the tab that section lives on (see
 * `SettingsTabs`).
 */
export function SettingsPage() {
  const settingsQuery = useSettings();
  const [unsaved, setUnsaved] = useState<ReadonlySet<string>>(() => new Set());
  const report = useCallback((id: string, dirty: boolean) => {
    setUnsaved((current) => {
      const next = new Set(current);
      if (dirty) next.add(id);
      else next.delete(id);
      return next;
    });
  }, []);

  return (
    <UnsavedContext.Provider value={report}>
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
              requests: <RequestsSection settings={settings} />,
              ask: <AskTab settings={settings} />,
              system: <SystemTab settings={settings} />,
            }}
          />
        )}
      </QueryBoundary>
      {unsaved.size > 0 && <LeaveGuard />}
    </div>
    </UnsavedContext.Provider>
  );
}
