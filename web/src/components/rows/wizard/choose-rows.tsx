import type { ReactNode, Ref } from "react";
import { Link } from "react-router";

import { Segmented } from "@/components/fields/segmented";
import { RowPosterPreview } from "@/components/rows/wizard/row-poster-preview";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { CONNECTIONS_SETTINGS } from "@/lib/rows/row-kinds";
import {
  foundLine,
  WHO_CHOICES,
  type Posters,
  type RowId,
  type RowPlan,
  type WizardAnswers,
} from "@/lib/rows/row-wizard";
import type { WizardFacts } from "@/lib/types";
import { cn } from "@/lib/utils";

const LEGEND = "mb-2 text-sm font-medium";

/** The first screen: two questions, already answered, and the rows that follow. */
export function ChooseRows({
  facts,
  plan,
  answers,
  onAnswers,
  disabled,
  inSetup,
  personName,
  extra,
  headingRef,
}: {
  facts: WizardFacts;
  plan: RowPlan;
  answers: WizardAnswers;
  onAnswers: (answers: WizardAnswers) => void;
  disabled: boolean;
  /** Setup has no Settings page to link to yet. */
  inSetup: boolean;
  /** Whose name the little posters show. */
  personName: string;
  /** Setup's name and size fields. */
  extra?: ReactNode;
  headingRef: Ref<HTMLHeadingElement>;
}) {
  const count = plan.rows.filter((row) => !row.removed).length;
  const removed = answers.removed ?? [];
  const toggleRow = (id: RowId) =>
    onAnswers({
      ...answers,
      removed: removed.includes(id) ? removed.filter((one) => one !== id) : [...removed, id],
    });

  return (
    <div className="space-y-5">
      <h2 ref={headingRef} tabIndex={-1} className="sr-only">
        Your answers
      </h2>
      <div className="space-y-1">
        <p className="text-sm">
          We picked these for your server. You can change every row later: its name, size, poster and who gets it.
        </p>
        <p className="text-sm text-muted-foreground">{foundLine(facts)}</p>
      </div>
      <div className="grid items-start gap-6 md:grid-cols-[minmax(0,5fr)_minmax(0,6fr)]">
        <div className="min-w-0 space-y-5">
          <fieldset disabled={disabled}>
            <legend className={LEGEND}>Who uses your server?</legend>
            <div className="space-y-2">
              {WHO_CHOICES.map((choice) => (
                <label key={choice.id} className="flex cursor-pointer items-start gap-3 text-sm">
                  <input
                    type="radio"
                    name="wizard-who"
                    className="mt-0.5 size-4 shrink-0 accent-foreground"
                    checked={plan.who === choice.id}
                    onChange={() => onAnswers({ ...answers, who: choice.id })}
                  />
                  {choice.label}
                </label>
              ))}
            </div>
          </fieldset>
          <fieldset disabled={disabled}>
            <legend className={LEGEND}>What would they like to find?</legend>
            <div className="space-y-2">
              {plan.ticks.map((tick) => (
                <label key={tick.goal} className="flex cursor-pointer items-start gap-3 text-sm">
                  <input
                    type="checkbox"
                    className="mt-0.5 size-4 shrink-0 accent-foreground"
                    checked={tick.checked}
                    disabled={tick.locked}
                    onChange={(event) =>
                      onAnswers({ ...answers, ticks: { ...answers.ticks, [tick.goal]: event.target.checked } })
                    }
                  />
                  {tick.label}
                </label>
              ))}
            </div>
          </fieldset>
          <fieldset disabled={disabled} className="space-y-2">
            <Segmented<Posters>
              legend="Posters"
              value={answers.posters ?? "shortlist"}
              onChange={(posters) => onAnswers({ ...answers, posters })}
              options={[
                { value: "shortlist", label: "Shortlist’s" },
                { value: "plex", label: "Plex’s own" },
              ]}
            />
            <p className="text-sm text-muted-foreground">They show in each library’s Collections tab.</p>
          </fieldset>
          {extra}
        </div>
        <section aria-labelledby="wizard-rows" className="min-w-0 space-y-3">
          <h3 id="wizard-rows" className="font-medium">
            Your {count} {count === 1 ? "row" : "rows"}
          </h3>
          <ul aria-label="Your rows" className="space-y-2">
            {plan.rows.map((row) => (
              <li
                key={row.id}
                className={cn("flex items-start justify-between gap-3 rounded-lg border bg-card p-3", row.removed && "border-dashed")}
              >
                {row.poster && <RowPosterPreview title={row.title} person={row.poster.person ? personName : ""} />}
                <div className="min-w-0 flex-1 space-y-1 [overflow-wrap:anywhere]">
                  <p className={cn("text-sm font-medium", row.removed && "text-muted-foreground line-through")}>
                    {row.title}
                  </p>
                  <p className="text-xs text-muted-foreground">{[row.why, row.gets].filter(Boolean).join(" ")}</p>
                  {row.existing && (
                    <Badge variant="secondary">
                      {inSetup ? "Included" : row.on ? "You have this" : "You have this, switched off"}
                    </Badge>
                  )}
                </div>
                {!row.on && (
                  <Button
                    variant="outline"
                    size="sm"
                    className="shrink-0"
                    disabled={disabled}
                    aria-label={`${row.removed ? "Add" : "Remove"} ${row.title}`}
                    onClick={() => toggleRow(row.id)}
                  >
                    {row.removed ? "Add" : "Remove"}
                  </Button>
                )}
              </li>
            ))}
          </ul>
          {plan.notSuggested.length > 0 && (
            <details className="text-sm text-muted-foreground">
              <summary className="cursor-pointer hover:text-foreground">
                Not suggested for you ({plan.notSuggested.length})
              </summary>
              <ul className="mt-2 space-y-1">
                {plan.notSuggested.map((one) => (
                  <li key={one.goal}>
                    {one.title}: {one.why}
                    {one.goal === "talk" &&
                      (inSetup ? (
                        " Go back to add one."
                      ) : (
                        <>
                          {" "}
                          <Link to={CONNECTIONS_SETTINGS} className="underline underline-offset-2 hover:text-foreground">
                            Add one in Settings
                          </Link>
                          .
                        </>
                      ))}
                  </li>
                ))}
              </ul>
            </details>
          )}
        </section>
      </div>
    </div>
  );
}
