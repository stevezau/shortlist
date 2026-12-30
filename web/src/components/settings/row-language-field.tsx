import { useId } from "react";

import { settingContainer, useModifiedMarks } from "@/components/settings/modified-marks";
import { TitleLine } from "@/components/settings/modified";
import { useSaveBarReport } from "@/components/settings/save-bar-context";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { useSettingsForm } from "@/lib/autosave";
import { settingString } from "@/lib/format";
import { DEFAULT_ROW_LANGUAGE, ROW_LANGUAGES, rowLanguageLabel } from "@/lib/rows/row-language";
import type { Settings } from "@/lib/types";

/** The language rows and seasons are named in (#335). Saved on its own: the server can refuse a language, and
 *  that must not hold back the fields beside it. */
export function RowLanguageField({ settings }: { settings: Settings }) {
  const { form, set, ...save } = useSettingsForm(
    { language: settingString(settings, "row.language", DEFAULT_ROW_LANGUAGE) },
    (next) => ({ "row.language": next.language }),
  );
  const setLanguage = (language: string) => set({ language });
  const id = useId();

  useSaveBarReport("row-language", save);

  const modified = useModifiedMarks()("row.language", form.language, { label: rowLanguageLabel, reset: setLanguage });

  return (
    <div id="row-language" {...settingContainer("space-y-3 px-4 py-4 sm:px-5")}>
      <TitleLine modified={modified} name="Language for row names">
        <Label htmlFor={id}>Language for row names</Label>
      </TitleLine>
      <Select
        id={id}
        className="sm:w-72"
        value={form.language}
        aria-describedby={`${id}-hint`}
        onChange={(event) => setLanguage(event.target.value)}
      >
        {ROW_LANGUAGES.map(({ code, label }) => (
          <option key={code} value={code} lang={code}>
            {label}
          </option>
        ))}
      </Select>
      <p id={`${id}-hint`} className="text-sm text-muted-foreground">
        Rows and seasons that still have the name Shortlist gave them are renamed too. Names you typed stay.
      </p>
    </div>
  );
}
