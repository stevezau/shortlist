import { useId } from "react";

import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { useArrOptions } from "@/lib/queries";

const APP_NAMES = { radarr: "Radarr", sonarr: "Sonarr" } as const;

/**
 * The two "where to file it" pickers for one app, filled from the app itself: no hunting for ids.
 * Settings chooses the value everything uses; a row's editor passes `inheritLabel`, which adds a
 * choice meaning "no value of my own" (0 and "").
 */
export function ArrFilingFields({
  service,
  profileId,
  rootFolder,
  onProfileChange,
  onFolderChange,
  inheritLabel,
  labels = { profile: "Quality", folder: "Save to" },
}: {
  /** Must be connected (address and key saved): its lists are read as soon as this is shown. */
  service: "radarr" | "sonarr";
  profileId: number;
  rootFolder: string;
  onProfileChange: (profileId: number) => void;
  onFolderChange: (rootFolder: string) => void;
  inheritLabel?: string;
  labels?: { profile: string; folder: string };
}) {
  const options = useArrOptions(service, true);
  const profileFieldId = useId();
  const folderFieldId = useId();
  const title = APP_NAMES[service];
  // A saved choice the list lacks still needs its own option: with none, the select shows the first
  // real one while requests go on being sent with the saved value. "Gone" only once the list is in.
  const unlisted = (saved: string) => (options.data ? `${saved} (no longer available)` : saved);
  const placeholder = (choose: string) => (
    <option value="" disabled={!inheritLabel}>
      {inheritLabel ?? (options.isPending ? "Loading…" : choose)}
    </option>
  );
  return (
    <div className="space-y-2">
      {options.isError && (
        <p className="text-sm text-destructive-text">
          Couldn&rsquo;t reach {title} to load its quality profiles and folders. Check its address and API key on the{" "}
          {title} card in Connections, and press Test there.
        </p>
      )}
      <div className="grid gap-3 sm:grid-cols-2">
        <div className="space-y-2">
          <Label htmlFor={profileFieldId}>{labels.profile}</Label>
          <Select
            id={profileFieldId}
            disabled={options.isPending}
            value={profileId || ""}
            onChange={(e) => onProfileChange(Number(e.target.value))}
          >
            {placeholder("Choose a quality profile")}
            {options.data?.quality_profiles.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
            {!options.isPending && profileId !== 0 && !options.data?.quality_profiles.some((p) => p.id === profileId) && (
              <option value={profileId}>{unlisted(`Profile #${profileId}`)}</option>
            )}
          </Select>
        </div>
        <div className="space-y-2">
          <Label htmlFor={folderFieldId}>{labels.folder}</Label>
          <Select
            id={folderFieldId}
            disabled={options.isPending}
            value={rootFolder}
            onChange={(e) => onFolderChange(e.target.value)}
          >
            {placeholder("Choose a folder")}
            {options.data?.root_folders.map((f) => (
              <option key={f.id} value={f.path}>
                {f.path}
              </option>
            ))}
            {!options.isPending && rootFolder !== "" && !options.data?.root_folders.some((f) => f.path === rootFolder) && (
              <option value={rootFolder}>{unlisted(rootFolder)}</option>
            )}
          </Select>
        </div>
      </div>
    </div>
  );
}
