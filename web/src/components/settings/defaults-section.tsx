import { ChevronRight } from "lucide-react";
import { useId } from "react";

import { RowSizeField } from "@/components/fields/row-size-field";
import { useModifiedMarks } from "@/components/settings/modified-marks";
import { ModifiedDefault } from "@/components/settings/modified";
import { useSaveBarReport } from "@/components/settings/save-bar-context";
import { SettingsPanel, SettingsSection } from "@/components/settings/section-layout";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { useSettingsForm } from "@/lib/autosave";
import { ROW_SIZE_DEFAULT } from "@/lib/constants";
import { renderRowName, settingNumber, settingString } from "@/lib/format";
import { DEFAULT_ROW_LANGUAGE, ROW_LANGUAGES, rowLanguageLabel } from "@/lib/rows/row-language";
import { unselectedClass } from "@/lib/selected";
import type { Settings } from "@/lib/types";
import { cn } from "@/lib/utils";

/** The name variables offered as chips, in the words `RowName` uses for them. */
const INSERTABLE = [
  { token: "library_name", words: "library name" },
  { token: "user", words: "user" },
  { token: "top_seed", words: "latest watch" },
];

/** The default row's name and size, and the language seasons and AI rows are named in (#335). */
export function DefaultsSection({ settings }: { settings: Settings }) {
  const { form, set, ...save } = useSettingsForm(
    {
      rowNameTpl: settingString(settings, "row.name_template", "✨ {library_name} Picked for You"),
      rowSize: settingNumber(settings, "row.size", ROW_SIZE_DEFAULT),
      language: settingString(settings, "row.language", DEFAULT_ROW_LANGUAGE),
    },
    (next) => ({ "row.name_template": next.rowNameTpl, "row.size": next.rowSize, "row.language": next.language }),
  );
  const { rowNameTpl, rowSize, language } = form;
  const setRowNameTpl = (value: string) => set({ rowNameTpl: value });
  const setRowSize = (value: number) => set({ rowSize: value });
  const setLanguage = (value: string) => set({ language: value });
  const rowNameId = useId();
  const languageId = useId();

  useSaveBarReport("row-defaults", save);

  const mark = useModifiedMarks();
  const mName = mark("row.name_template", rowNameTpl, { label: (template) => template, reset: setRowNameTpl });
  const mSize = mark("row.size", rowSize, {
    fromDefault: Number,
    label: (count) => `${count} titles`,
    reset: setRowSize,
  });
  const mLanguage = mark("row.language", language, { label: rowLanguageLabel, reset: setLanguage });

  return (
    <SettingsSection
      id="row-defaults"
      title="Row defaults"
      description="The name and size of the Picked for You row, and the language rows are named in. A new name is applied on Plex for everyone straight away."
    >
      <SettingsPanel>
        <div className="space-y-3 px-4 py-4 sm:px-5">
          <Label htmlFor={rowNameId}>
            Row name template
          </Label>
          <ModifiedDefault modified={mName} name="Row name template" />
          <Input
            className="max-w-xl"
            id={rowNameId}
            value={rowNameTpl}
            onChange={(event) => setRowNameTpl(event.target.value)}
          />
          <div className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground" role="group" aria-label="Insert a name variable">
            <span className="mr-1">Insert</span>
            {INSERTABLE.map(({ token, words }) => (
              <button
                key={token}
                type="button"
                aria-label={`Insert ${words}`}
                onClick={() => setRowNameTpl(`${rowNameTpl}${rowNameTpl.endsWith(" ") ? "" : " "}{${token}}`)}
                className={cn("rounded-full border px-2.5 py-1 text-xs transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring", unselectedClass)}
              >
                + {words}
              </button>
            ))}
          </div>
          <details className="group text-xs text-muted-foreground">
            <summary className="flex w-fit cursor-pointer items-center gap-1.5 text-accent-foreground underline-offset-2 hover:underline list-none [&::-webkit-details-marker]:hidden"><ChevronRight aria-hidden="true" className="h-3.5 w-3.5 shrink-0 transition-transform group-open:rotate-90 motion-reduce:transition-none" />How name variables work</summary>
            <p className="max-w-prose pt-2 leading-relaxed">{"{library_name}"} becomes Movies or TV Shows, {"{user}"} the person’s name and {"{top_seed}"} their latest watch.</p>
          </details>
          <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 rounded-md border bg-elevated px-3 py-2.5">
            <span className="text-xs text-muted-foreground">On Plex this looks like</span>
            <span className="font-medium text-foreground [overflow-wrap:anywhere]">
              {renderRowName(rowNameTpl) || "✨ Picked for You"}
            </span>
          </div>
        </div>
        <div className="px-4 py-4 sm:px-5">
          <RowSizeField value={rowSize} onChange={setRowSize} />
          <ModifiedDefault modified={mSize} name="How many titles" />
        </div>
        <div id="row-language" className="space-y-3 px-4 py-4 sm:px-5">
          <Label htmlFor={languageId}>Language for row names</Label>
          <ModifiedDefault modified={mLanguage} name="Language for row names" />
          <Select
            id={languageId}
            className="sm:w-72"
            value={language}
            aria-describedby={`${languageId}-hint`}
            onChange={(event) => setLanguage(event.target.value)}
          >
            {ROW_LANGUAGES.map(({ code, label }) => (
              <option key={code} value={code} lang={code}>
                {label}
              </option>
            ))}
          </Select>
          <p id={`${languageId}-hint`} className="text-sm text-muted-foreground">
            Seasons use it from each row’s next run, and AI uses it for new row names. Names you typed stay as they are.
          </p>
        </div>
      </SettingsPanel>
    </SettingsSection>
  );
}
