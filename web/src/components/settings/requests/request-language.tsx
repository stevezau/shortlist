import { useId } from "react";

import { Segmented } from "@/components/fields/segmented";
import { ANCHOR } from "@/components/settings/requests/shared";
import type { RequestsFormState } from "@/components/settings/requests/use-requests-form";
import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/select";
import {
  COMMON_LANGUAGES,
  LANGUAGE_MODE_HINTS,
  LANGUAGE_MODE_LABELS,
  LANGUAGE_MODES,
  languageName,
} from "@/lib/requests/request-language";
import { selectedClass } from "@/lib/selected";
import { cn } from "@/lib/utils";

/** Which original languages a title may be in, and which ones the owner named. */
export function RequestLanguage({ requests }: { requests: RequestsFormState }) {
  const { form, set } = requests;
  const addLanguageId = useId();
  return (
    <div id="request-language" className={cn("space-y-2", ANCHOR)}>
      <Segmented
        legend="Language"
        value={form.languageMode}
        options={LANGUAGE_MODES.map((mode) => ({
          value: mode,
          label: LANGUAGE_MODE_LABELS[mode],
        }))}
        onChange={(languageMode) => set({ languageMode })}
      />
      <p className="text-sm text-muted-foreground">
        {LANGUAGE_MODE_HINTS[form.languageMode]}
      </p>
      {form.languageMode !== "any" && (
        <div className="space-y-2 pt-1">
          <div className="flex flex-wrap items-center gap-2">
            {form.preferredLanguages.map((code) => (
              <span
                key={code}
                className={cn("inline-flex items-center gap-1.5 rounded-full border py-1 pl-3 pr-1 text-sm", selectedClass)}
              >
                {languageName(code)}
                <span className="font-mono text-xs text-muted-foreground">
                  {code}
                </span>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  className="h-6 w-6 rounded-full p-0"
                  aria-label={`Remove ${languageName(code)}`}
                  onClick={() =>
                    set({
                      preferredLanguages:
                        form.preferredLanguages.filter(
                          (c) => c !== code,
                        ),
                    })
                  }
                >
                  &times;
                </Button>
              </span>
            ))}
            <Select
              compact
              id={addLanguageId}
              aria-label="Add a language"
              className="text-sm"
              value=""
              onChange={(e) => {
                const code = e.target.value;
                if (!code) return;
                set({
                  preferredLanguages: [
                    ...form.preferredLanguages,
                    code,
                  ],
                });
              }}
            >
              <option value="">Add a language…</option>
              {COMMON_LANGUAGES.filter(
                (c) => !form.preferredLanguages.includes(c),
              ).map((c) => (
                <option key={c} value={c}>
                  {languageName(c)} ({c})
                </option>
              ))}
            </Select>
          </div>
          {form.preferredLanguages.length === 0 && (
            <p role="alert" className="text-sm text-destructive-text">
              {form.languageMode === "only"
                ? "With no languages listed, Shortlist will never ask for anything. Add at least one."
                : "With no languages listed, every title Shortlist can identify a language for counts as another language and has to clear the higher rating."}
            </p>
          )}
        </div>
      )}
    </div>
  );
}
