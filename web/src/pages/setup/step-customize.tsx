import { useEffect, useId, useRef, useState } from "react";

import { FakePlexRow } from "@/components/fake-plex-row";
import { ErrorState } from "@/components/query-boundary";
import { RowSizeField } from "@/components/fields/row-size-field";
import { RowWizard } from "@/components/rows/wizard/row-wizard";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ROW_SIZE_DEFAULT } from "@/lib/constants";
import { renderRowName, settingString } from "@/lib/format";
import { useSaveSettings, useSettings } from "@/lib/queries";
import { cn } from "@/lib/utils";

import type { StepProps } from "./step-props";

const STATIC_TPL = "✨ {library_name} Picked for You";
const EMOJI_CHOICES = ["✨", "🍿", "🎬", "⭐", "🔥", "❤️"];

type TemplateChoice = "static" | "custom";

/**
 * Step 6: which rows to start with, and Picked for You's name (with a live preview) and size. Rows are made
 * with no schedule; finishing setup schedules every row.
 */
export function StepCustomize({ data, update, next, back }: StepProps) {
  const [choice, setChoice] = useState<TemplateChoice>("static");
  const [customTpl, setCustomTpl] = useState("✨ Fresh picks");
  const [rowSize, setRowSize] = useState(ROW_SIZE_DEFAULT);
  const [changed, setChanged] = useState(false);
  const customId = useId();

  // Re-entering this step (Back/Next) remounts it — the wizard swaps the component per step — so
  // seed the fields from what is already saved, once, when settings arrive. Without this the three
  // fields above silently reset to their literals and the next save wrote those defaults OVER the
  // owner's stored values. Same pattern as `step-tmdb`, for the same reason.
  const settings = useSettings();
  const seeded = useRef(false);
  useEffect(() => {
    const saved = settings.data;
    // Not while a cached copy is being read again: it may predate the last save.
    if (seeded.current || !saved || settings.isFetching) return;
    seeded.current = true;
    const savedTpl = settingString(saved, "row.name_template");
    const savedSize = saved["row.size"];
    // Functional updaters: if the fetch was slow and the owner already picked something, their
    // choice wins. An absent saved value never overwrites what they chose.
    //
    // All three called unconditionally at the effect's top level, exactly as `step-tmdb` does.
    // Wrapping them in `if (savedTpl)` reads more naturally but trips
    // `react-hooks/set-state-in-effect`, which is an ERROR in this config and would fail CI's lint
    // job — so the "is there anything to apply?" test lives inside each updater instead.
    setChoice((cur) => (cur !== "static" || !savedTpl || savedTpl === STATIC_TPL ? cur : "custom"));
    setCustomTpl((cur) => (!savedTpl || savedTpl === STATIC_TPL ? cur : savedTpl));
    setRowSize((cur) =>
      typeof savedSize === "number" && savedSize > 0 && cur === ROW_SIZE_DEFAULT
        ? savedSize
        : cur,
    );
  }, [settings.data, settings.isFetching]);

  const template = choice === "static" ? STATIC_TPL : customTpl;

  const nameMissing = !template.trim();

  const save = useSaveSettings();
  // Rows are made from what is saved, so the name and size are saved first.
  const saveChoices = () => save.mutateAsync({ "row.name_template": template, "row.size": rowSize });

  const templateOptions: { id: TemplateChoice; label: string; hint: string }[] = [
    {
      id: "static",
      label: renderRowName(STATIC_TPL),
      hint: "One name per library, e.g. Movies Picked for You.",
    },
    { id: "custom", label: "Custom…", hint: "Write your own name." },
  ];

  const fields = (
    <details className="rounded-lg border bg-card p-3.5">
      <summary className="cursor-pointer text-sm font-medium">Name and size of Picked for You</summary>
      <div className="mt-4 space-y-6">
        <fieldset className="space-y-3">
          <legend className="text-xs font-semibold uppercase tracking-widest text-muted-foreground">Row name</legend>
          <div className="grid gap-2">
            {templateOptions.map((option) => (
              <button
                key={option.id}
                type="button"
                onClick={() => {
                  setChoice(option.id);
                  setChanged(true);
                }}
                aria-pressed={choice === option.id}
                className={cn(
                  "flex min-h-18 items-start gap-3 rounded-lg border bg-card p-3.5 text-left transition-colors hover:border-primary/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                  choice === option.id && "border-primary/60 bg-raised shadow-selected-y",
                )}
              >
                <span aria-hidden="true" className={cn("mt-1 grid size-4 shrink-0 place-items-center rounded-full border", choice === option.id ? "border-primary" : "border-muted-foreground/50")}>
                  {choice === option.id && <span className="size-2 rounded-full bg-primary" />}
                </span>
                <div className="min-w-0 flex-1 space-y-1">
                    <p className="text-sm font-medium leading-snug">
                      {option.label}
                    </p>
                    <p className="text-xs text-muted-foreground">{option.hint}</p>
                </div>
              </button>
            ))}
          </div>
        </fieldset>

        {choice === "custom" && (
          <div className="space-y-2">
            <Label htmlFor={customId}>Custom row name</Label>
            <Input
              id={customId}
              value={customTpl}
              onChange={(event) => {
                setCustomTpl(event.target.value);
                setChanged(true);
              }}
              aria-invalid={nameMissing}
            />
            {nameMissing && <p className="text-xs text-destructive-text">Enter a name</p>}
            <div className="flex flex-wrap gap-1">
              {EMOJI_CHOICES.map((emoji) => (
                <Button
                  key={emoji}
                  type="button"
                  variant="outline"
                  size="sm"
                  aria-label={`Add ${emoji}`}
                  onClick={() => {
                    setCustomTpl((current) => `${current}${emoji}`);
                    setChanged(true);
                  }}
                >
                  {emoji}
                </Button>
              ))}
            </div>
            <p className="text-xs text-muted-foreground">
              <span className="font-mono">{"{library_name}"}</span>: the library.{" "}
              <span className="font-mono">{"{user}"}</span>: the person.{" "}
              <span className="font-mono">{"{top_seed}"}</span>: their latest watch.
            </p>
          </div>
        )}

        <RowSizeField
          value={rowSize}
          onChange={(size) => {
            setRowSize(size);
            setChanged(true);
          }}
          presets={[10, 15, 20]}
        />

        <section aria-label="Preview" className="overflow-hidden rounded-xl border bg-card">
          <div className="flex items-center justify-between border-b px-5 py-4">
            <h3 className="text-sm font-medium">Preview</h3>
          </div>
          <div className="space-y-3 px-5 pb-5 pt-6">
          <FakePlexRow title={nameMissing ? "Your row name" : renderRowName(template)} />
          <p className="text-xs text-muted-foreground">Showing 4 of {rowSize} titles</p>
          </div>
          <p className="border-t bg-background/60 px-5 py-4 text-xs leading-relaxed text-muted-foreground">
            Example titles. Real picks appear after the first run.
          </p>
        </section>
      </div>
    </details>
  );

  return (
    <RowWizard
      answers={data.rowAnswers ?? {}}
      onAnswers={(rowAnswers) => update({ rowAnswers })}
      onDone={() => {
        update({ customized: true });
        next();
      }}
      setup={{
        pickedName: template,
        save: saveChoices,
        rowSize,
        changed,
        given: data.setup_rows ?? [],
        onGiven: (setup_rows) => update({ setup_rows }),
        blocked: nameMissing || settings.isFetching || settings.isError,
        extra: (
          <>
            {settings.isError && <ErrorState error={settings.error} onRetry={() => void settings.refetch()} />}
            {fields}
          </>
        ),
        ...(back ? { back } : {}),
      }}
    />
  );
}
