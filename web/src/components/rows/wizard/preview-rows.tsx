import { useId, type Ref } from "react";

import { MutationAlert } from "@/components/mutation-alert";
import { ErrorState } from "@/components/query-boundary";
import { AiListNow } from "@/components/rows/wizard/ai-list-now";
import { PosterShelf } from "@/components/rows/wizard/poster-shelf";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { personName } from "@/lib/people/user-names";
import {
  dayAndMonth,
  isAiList,
  previewPeople,
  rowResult,
  type PreparedRow,
} from "@/lib/rows/row-wizard";
import type { RowWizardState } from "@/lib/rows/use-row-wizard";
import { isBetweenSeasons } from "@/lib/seasons/seasons";
import type { User } from "@/lib/types";

/** The second screen: one person's rows, worked out for real by dry runs. */
export function PreviewRows({
  wizard,
  prepared,
  users,
  person,
  onPerson,
  headingRef,
}: {
  wizard: RowWizardState;
  prepared: PreparedRow[];
  users: User[];
  person: User | undefined;
  onPerson: (id: number) => void;
  headingRef: Ref<HTMLHeadingElement>;
}) {
  const selectId = useId();
  const { people } = previewPeople(users);
  const runs = [wizard.own, wizard.shared];
  const waiting = runs.some(
    ({ start, run }) => start.isPending || (start.data !== undefined && !run.isError && !run.data?.finished_at),
  );

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="min-w-0 space-y-1">
          <h2 ref={headingRef} tabIndex={-1} className="text-lg font-semibold [overflow-wrap:anywhere]">
            {person ? `This is what ${personName(person)} would see` : "Your rows"}
          </h2>
          <p className="text-sm text-muted-foreground">
            {person ? "These are real picks from your library." : "No one is switched on, so there is nothing to preview."}
          </p>
        </div>
        {person && (
          <div className="min-w-0 max-w-full space-y-1">
            <Label htmlFor={selectId}>Person</Label>
            <Select id={selectId} value={person.id} onChange={(event) => onPerson(Number(event.target.value))}>
              {people.map((user) => (
                <option key={user.id} value={user.id}>
                  {personName(user)}
                </option>
              ))}
            </Select>
          </div>
        )}
      </div>

      {waiting && person && (
        <p role="status" className="text-sm text-muted-foreground">
          Working out these rows. This can take a few minutes, and you don’t have to wait for it.
        </p>
      )}
      {runs.map(({ start, run }, index) => (
        <div key={index} className="empty:hidden">
          {start.isError && (
            <MutationAlert
              error={start.error}
              fallback="Couldn’t work out these rows."
              onRetry={() => start.variables && start.mutate(start.variables)}
            />
          )}
          {start.data && run.isError && <ErrorState error={run.error} onRetry={() => void run.refetch()} />}
          {run.data?.status === "error" && (
            <MutationAlert
              error={null}
              fallback={run.data.error ?? "Working out these rows failed."}
              onRetry={() => start.variables && start.mutate(start.variables)}
            />
          )}
        </div>
      ))}

      <ul aria-label="Rows preview" className="space-y-5">
        {prepared.map((one) => (
          <li key={one.collection.id} className="min-w-0 space-y-2">
            <PreviewRow one={one} wizard={wizard} person={person} />
          </li>
        ))}
      </ul>
    </div>
  );
}

function Title({ children }: { children: string }) {
  return <h3 className="text-sm font-medium [overflow-wrap:anywhere]">{children}</h3>;
}

function PreviewRow({ one, wizard, person }: { one: PreparedRow; wizard: RowWizardState; person: User | undefined }) {
  const note = "text-sm text-muted-foreground";
  if (isAiList(one)) {
    return (
      <>
        <Title>{one.row.title}</Title>
        {one.collection.enabled ? (
          <p className={note}>This row is already on.</p>
        ) : (
          // A list for everyone is the same whoever is picked, and making it again costs tokens.
          <AiListNow
            key={one.collection.agent_scope === "person" ? person?.id : undefined}
            collection={one.collection}
            person={person}
          />
        )}
      </>
    );
  }
  if (isBetweenSeasons(one.collection)) {
    const next = one.collection.season_status?.next;
    return (
      <>
        <Title>{one.row.title}</Title>
        <p className={note}>{next ? `Shows from ${dayAndMonth(next.starts)}.` : "Shows when its season starts."}</p>
      </>
    );
  }
  const shared = one.collection.build === "shared";
  if (!shared && !person) return <Title>{one.row.title}</Title>;
  const { start, run } = shared ? wizard.shared : wizard.own;
  const result = rowResult(one, run.data, person);
  if (result.state === "titles") {
    return (
      <>
        {result.shelves.map((shelf) => (
          <div key={shelf.key} className="space-y-2">
            <Title>{shelf.name}</Title>
            <PosterShelf
              picks={shelf.picks.map((pick) => ({ key: pick.rank, ratingKey: pick.rating_key, title: pick.title }))}
            />
          </div>
        ))}
      </>
    );
  }
  return (
    <>
      <Title>{one.row.title}</Title>
      {result.state === "note" ? (
        <p className={note}>{result.note}</p>
      ) : (
        !start.isError && !run.isError && <Skeleton aria-hidden="true" className="h-20 w-full" />
      )}
    </>
  );
}
