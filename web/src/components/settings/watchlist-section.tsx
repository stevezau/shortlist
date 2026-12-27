import { NumberInput } from "@/components/fields/number-input";
import { SaveStatus } from "@/components/save-status";
import { SettingsPanel, SettingsSection } from "@/components/settings/section-layout";
import { Label } from "@/components/ui/label";
import { useSettingsForm } from "@/lib/autosave";
import { settingNumber } from "@/lib/format";
import type { Settings } from "@/lib/types";

type WatchlistMode = "off" | "wait" | "send_suggested" | "send_all";

const MODES: { value: WatchlistMode; label: string; hint?: string }[] = [
  { value: "off", label: "Do nothing" },
  { value: "wait", label: "Ask me first", hint: "It waits on the Requests page until you press Send." },
  {
    value: "send_suggested",
    label: "Request it if Shortlist suggested it",
    hint: "To them or to anyone else, in the email or the row in Plex. Anything else waits for you.",
  },
  { value: "send_all", label: "Request everything they add" },
];
/** The server's ceiling (`MAX_WATCHLIST_WEEKLY`). */
const MAX_WEEKLY = 50;

const readForm = (settings: Settings) => ({
  mode: MODES.find((mode) => mode.value === settings["requests.watchlist_mode"])?.value ?? "off",
  weekly: settingNumber(settings, "requests.watchlist_weekly", 5),
});

/** Watchlist requests: what adding a title to a Plex Watchlist does. The email and the trailer row both rely on it. */
export function WatchlistSection({ settings }: { settings: Settings }) {
  const { form, set, ...save } = useSettingsForm(readForm(settings), (next) => ({
    "requests.watchlist_mode": next.mode,
    "requests.watchlist_weekly": next.weekly,
  }));
  return (
    <SettingsSection
      id="watchlist-requests"
      title="Watchlist requests"
      description="People ask for a title by adding it to their Plex Watchlist. Choose what happens when your server doesn’t have it."
    >
      <SettingsPanel>
        <div className="space-y-4 p-4 sm:px-5">
          <fieldset className="space-y-2">
            <legend className="mb-2 text-sm font-medium">When someone adds a title to their Watchlist</legend>
            {MODES.map((mode) => (
              <label
                key={mode.value}
                className="flex cursor-pointer items-start gap-3 rounded-md border px-3 py-2.5 text-sm has-[:checked]:border-primary"
              >
                <input
                  type="radio"
                  name="watchlist-mode"
                  checked={form.mode === mode.value}
                  onChange={() => set({ mode: mode.value })}
                  aria-describedby={mode.hint ? `watchlist-${mode.value}-hint` : undefined}
                  aria-label={mode.label}
                  className="mt-0.5 h-4 w-4 shrink-0 accent-primary"
                />
                <span>
                  <span className="block font-medium">{mode.label}</span>
                  {mode.hint && (
                    <span id={`watchlist-${mode.value}-hint`} className="block text-muted-foreground">
                      {mode.hint}
                    </span>
                  )}
                </span>
              </label>
            ))}
          </fieldset>
          {(form.mode === "send_all" || form.mode === "send_suggested") && (
            <div className="space-y-2">
              <Label htmlFor="watchlist-weekly" className="block">
                Most titles requested for one person per week
              </Label>
              <NumberInput
                id="watchlist-weekly"
                min={1}
                max={MAX_WEEKLY}
                value={form.weekly}
                onCommit={(weekly) => set({ weekly })}
                className="w-24"
              />
            </div>
          )}
          {form.mode !== "off" && (
            <p className="max-w-prose text-sm text-muted-foreground">
              Checked every 30 minutes. Titles already on a Watchlist when you change this wait for you, and titles you
              deleted before are left out.
            </p>
          )}
          {(save.isPending || save.isError || save.saved) && (
            <SaveStatus
              isPending={save.isPending}
              isError={save.isError}
              error={save.error}
              saved={save.saved}
              onRetry={save.retry}
            />
          )}
        </div>
      </SettingsPanel>
    </SettingsSection>
  );
}
