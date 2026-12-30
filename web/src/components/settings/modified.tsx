import type { ReactNode } from "react";

import type { Modified } from "@/components/settings/modified-marks";
import { Button } from "@/components/ui/button";

/** Past this, or for a list, the default is named only in the button's accessible name. */
const MAX_SHOWN_DEFAULT = 24;

/**
 * The one mark on a changed setting: the way back. Pressing it removes the button, so focus moves to the
 * setting it sat in (see `settingContainer`).
 */
export function ModifiedDefault({ modified, name }: { modified?: Modified; name: string }) {
  if (!modified) return null;
  const { defaultLabel, reset } = modified;
  const short = defaultLabel.length <= MAX_SHOWN_DEFAULT && !defaultLabel.includes(",");
  return (
    <Button
      type="button"
      variant="outline"
      size="sm"
      // Pulled into the line's own height, so changing a setting doesn't move what's below it.
      className="-my-1 h-7"
      aria-label={`Reset ${name} to ${defaultLabel}`}
      onClick={(event) => {
        const setting = event.currentTarget.closest<HTMLElement>("[data-setting]");
        reset();
        if (!setting) return;
        setting.tabIndex = -1;
        setting.focus();
      }}
    >
      {short ? `Reset to ${defaultLabel}` : "Reset"}
    </Button>
  );
}

/** A setting's title, with the way back at the end of the line. */
export function TitleLine({ modified, name, children }: { modified?: Modified; name: string; children: ReactNode }) {
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
      {children}
      <ModifiedDefault modified={modified} name={name} />
    </div>
  );
}
