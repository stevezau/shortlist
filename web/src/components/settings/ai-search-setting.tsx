import { MutationAlert } from "@/components/mutation-alert";
import { SettingRow } from "@/components/settings/section-layout";
import { Switch } from "@/components/ui/switch";
import { AI_SEARCH } from "@/lib/library-ai";
import { useSaveSettings } from "@/lib/queries";
import type { Settings } from "@/lib/types";

const LABEL = "Let your AI help with Library searches";

/** Where the answer to the Library page's one-time question can be changed. */
export function AiSearchSetting({ settings }: { settings: Settings }) {
  const save = useSaveSettings();
  return (
    <SettingRow
      id="library-ai-search"
      title={LABEL}
      description="Your AI gets the words you type, your filters, and the names of your genres and countries, not your titles. Picking for a person and Look further with AI do send titles, and work with this off."
      control={
        <Switch
          checked={save.isPending ? save.variables[AI_SEARCH] === true : settings[AI_SEARCH] === true}
          aria-label={LABEL}
          onCheckedChange={(on) => save.mutate({ [AI_SEARCH]: on })}
        />
      }
    >
      {save.isError && <MutationAlert error={save.error} fallback="Couldn’t save that. Try again." />}
    </SettingRow>
  );
}
