import { ArrowLeft } from "lucide-react";
import { useCallback, useRef, useState, type ReactNode } from "react";
import { Link } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { ErrorState } from "@/components/query-boundary";
import { ChooseRows } from "@/components/rows/wizard/choose-rows";
import { PreviewRows } from "@/components/rows/wizard/preview-rows";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { ROW_SIZE_DEFAULT } from "@/lib/constants";
import { settingNumber, settingString } from "@/lib/format";
import { useCollections, useSettings, useUsers } from "@/lib/queries";
import { personName } from "@/lib/people/user-names";
import { maxSeedsSeed, refreshDaysSeed } from "@/lib/rows/row-globals";
import { rowLanguage } from "@/lib/rows/row-language";
import { planRows, previewPeople, type PreparedRow, type WizardAnswers } from "@/lib/rows/row-wizard";
import { useRowWizard, useWizardFacts } from "@/lib/rows/use-row-wizard";

export interface SetupOptions {
  /** Picked for You's name as typed, which may not be saved yet. */
  pickedName: string;
  /** Saves it before any row is made. */
  save: () => Promise<unknown>;
  /** The name and size fields can't be saved as they are. */
  blocked: boolean;
  /** The size typed for Picked for You. */
  rowSize?: number;
  /** The owner changed the name or size. */
  changed?: boolean;
  /** The rows an earlier visit gave setup's defaults to, and where to keep them. */
  given: readonly number[];
  onGiven: (ids: number[]) => void;
  extra: ReactNode;
  back?: () => void;
}

/**
 * The two screens of "Choose your rows", for setup and for /rows/suggested. Nothing goes on Plex until
 * "Put these rows on Plex", or in setup until it is finished.
 */
export function RowWizard({
  answers,
  onAnswers,
  onDone,
  setup,
}: {
  answers: WizardAnswers;
  onAnswers: (answers: WizardAnswers) => void;
  /** Told the run that was started, or null when none was. */
  onDone: (runId: number | null) => void;
  setup?: SetupOptions;
}) {
  const facts = useWizardFacts();
  const collections = useCollections();
  const settings = useSettings();
  const users = useUsers();
  const wizard = useRowWizard();
  const [prepared, setPrepared] = useState<PreparedRow[] | null>(null);
  const [personId, setPersonId] = useState<number | null>(null);
  const focusNext = useRef(false);
  const headingRef = useCallback((node: HTMLHeadingElement | null) => {
    if (node && focusNext.current) {
      focusNext.current = false;
      node.focus();
    }
  }, []);

  const loading = facts.isPending || collections.isPending || settings.isPending || users.isPending;
  const failed = [facts, collections, settings, users].find((query) => query.data === undefined && query.isError);
  const back = setup?.back && (
    <Button variant="ghost" onClick={setup.back}>
      <ArrowLeft aria-hidden="true" />
      Back
    </Button>
  );
  if (failed) {
    return (
      <div className="space-y-4">
        <ErrorState error={failed.error} onRetry={() => void failed.refetch()} />
        {back}
      </div>
    );
  }
  if (loading || !facts.data || !collections.data || !settings.data || !users.data) {
    return (
      <div className="space-y-4">
        <div role="status" aria-label="Loading your rows" className="space-y-3">
          <Skeleton className="h-5 w-2/3" />
          <Skeleton className="h-64 w-full" />
        </div>
        {back}
      </div>
    );
  }

  const plan = planRows({
    facts: facts.data,
    answers,
    rows: collections.data.filter((row) => !wizard.madeIds.includes(row.id)),
    globalMaxSeeds: maxSeedsSeed(settings.data),
    pickedName: setup?.pickedName ?? settingString(settings.data, "row.name_template"),
    language: rowLanguage(settings.data),
    rowSize: setup?.rowSize ?? settingNumber(settings.data, "row.size", ROW_SIZE_DEFAULT),
    refreshDays: refreshDaysSeed(settings.data),
    ...(setup ? { schedule: "", setup: true, given: setup.given } : {}),
  });
  const { people, first } = previewPeople(users.data);
  const person = people.find((user) => user.id === personId) ?? first;
  const { prepare, confirm } = wizard;
  const busy = prepare.isPending || confirm.isPending;
  const nothing = plan.rows.every((row) => row.removed);
  // Rows already switched on are kept as they are, so with nothing else in the list there is nothing to add.
  const wanted = plan.rows.filter((row) => !row.removed);
  const haveAll = !setup && wanted.length > 0 && wanted.every((row) => row.on);
  const cannotStart = busy || nothing || Boolean(setup?.blocked);

  const make = (then: (made: PreparedRow[]) => void) => {
    confirm.reset();
    prepare.mutate({ rows: plan.rows, ...(setup ? { before: setup.save } : {}) }, { onSuccess: then });
  };
  const showTitles = () =>
    make((made) => {
      focusNext.current = true;
      setPrepared(made);
      void wizard.preview(made, person);
    });
  const putOnPlex = (rows: PreparedRow[]) =>
    confirm.mutate(
      {
        prepared: rows,
        run: !setup,
        ...(setup
          ? {
              setupDefaults: {
                pickedName: setup.pickedName,
                posters: (answers.posters ?? "shortlist") === "shortlist",
                given: setup.given,
                onGiven: setup.onGiven,
              },
            }
          : {}),
      },
      { onSuccess: onDone },
    );

  if (prepared) {
    return (
      <div className="space-y-5">
        <PreviewRows
          wizard={wizard}
          prepared={prepared}
          users={users.data}
          person={person}
          headingRef={headingRef}
          onPerson={(id) => {
            setPersonId(id);
            void wizard.previewFor(
              prepared,
              people.find((user) => user.id === id),
            );
          }}
        />
        {confirm.isError && (
          <MutationAlert
            error={confirm.error}
            fallback={setup ? "Couldn’t use these rows. Try again." : "Couldn’t put the rows on Plex. Try again."}
          />
        )}
        <div className="flex flex-wrap gap-3 border-t pt-4">
          <Button onClick={() => putOnPlex(prepared)} loading={confirm.isPending}>
            {setup ? "Use these rows" : "Put these rows on Plex"}
          </Button>
          <Button
            variant="outline"
            disabled={confirm.isPending}
            onClick={() => {
              focusNext.current = true;
              confirm.reset();
              prepare.reset();
              setPrepared(null);
            }}
          >
            Change something
          </Button>
        </div>
        <p className="text-sm text-muted-foreground">
          {setup && "They go on Plex at the first run. "}
          {plan.who === "solo" || facts.data.people <= 1
            ? "You can change or remove any row later."
            : `All ${facts.data.people.toLocaleString()} people get their own rows. You can change or remove any row later.`}
        </p>
      </div>
    );
  }

  return (
    <div className="space-y-5">
      <ChooseRows
        facts={facts.data}
        plan={plan}
        answers={answers}
        onAnswers={(next) => {
          prepare.reset();
          onAnswers(next);
        }}
        disabled={busy}
        inSetup={setup !== undefined}
        personName={first ? personName(first) : ""}
        extra={setup?.extra}
        headingRef={headingRef}
      />
      {prepare.isError && <MutationAlert error={prepare.error} fallback="Couldn’t add the rows. Try again." />}
      {confirm.isError && <MutationAlert error={confirm.error} fallback="Couldn’t use these rows. Try again." />}
      {haveAll ? (
        <div className="flex flex-wrap items-center justify-between gap-3 border-t pt-4">
          <p className="text-sm text-muted-foreground">
            You already have all of these rows. Tick something else to add one.
          </p>
          <Button variant="outline" asChild>
            <Link to="/rows">Go to Rows</Link>
          </Button>
        </div>
      ) : (
        <div className="flex flex-wrap items-center justify-between gap-3 border-t pt-4">
          {back ?? <span className="text-sm text-muted-foreground">Nothing goes on Plex yet.</span>}
          <div className="flex flex-wrap items-center gap-3">
            {setup && (
              <Button variant="ghost" disabled={cannotStart} onClick={() => make(putOnPlex)}>
                {setup.changed || Object.keys(answers).length > 0 ? "Use these rows" : "Use the suggested rows"}
              </Button>
            )}
            <Button onClick={showTitles} disabled={cannotStart} loading={prepare.isPending}>
              Show me real titles
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}
