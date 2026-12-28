import { Plus, Rows3 } from "lucide-react";
import { Link, useNavigate } from "react-router";

import { PageHeader } from "@/components/page-header";
import { QueryBoundary, EmptyState } from "@/components/query-boundary";
import { RowCard } from "@/components/rows/row-card";
import { SuggestionsPanel } from "@/components/rows/suggestions-panel";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { useCollections, useSettings, useUsers } from "@/lib/queries";

function RowsSkeleton() {
  return (
    <div className="space-y-3">
      {Array.from({ length: 3 }, (_, i) => (
        <Skeleton key={i} className="h-20 w-full" />
      ))}
    </div>
  );
}

export function RowsPage() {
  const collectionsQuery = useCollections();
  const usersQuery = useUsers();
  const paused = useSettings().data?.["paused_all"] === true;
  const navigate = useNavigate();
  // Adding starts on its own page: pick a kind, name it, choose who gets it.
  const addRow = () => navigate("/rows/new");

  return (
    <div>
      <PageHeader
        title="Rows"
        subtitle="Rows Shortlist builds on each person’s Home screen."
        actions={
          <>
            <Button variant="outline" onClick={() => navigate("/rows/suggested")}>
              Suggest rows
            </Button>
            <Button
              onClick={addRow}
              // Without the user list, the editor's audience picker would offer nobody to choose —
              // and an owner could save "chosen people: none" believing they'd picked everyone.
              disabled={!usersQuery.isSuccess}
            >
              <Plus aria-hidden="true" />
              Add a row
            </Button>
          </>
        }
      />

      {paused && (
        <p className="mb-4 text-sm text-warning">
          Everyone is paused, so no rows build.{" "}
          <Link to="/settings/system" className="text-foreground underline underline-offset-4">
            Resume all on the System tab in Settings
          </Link>
        </p>
      )}

      {/* Every row's audience is a statement about PEOPLE. A failed users query must not collapse to
          `[]`, which would turn "Sarah & Mike" into "No one yet" on a row that really does reach them.
          Nothing here renders until we actually know who the users are. */}
      <QueryBoundary query={usersQuery} skeleton={<RowsSkeleton />}>
        {(users) => (
          <>
            <SuggestionsPanel />
            <QueryBoundary
              query={collectionsQuery}
              skeleton={<RowsSkeleton />}
              isEmpty={(rows) => rows.length === 0}
              empty={
                <EmptyState
                  icon={Rows3}
                  title="No rows yet"
                  hint="Add one to get started."
                  action={
                    // Outline: the header's "Add a row" is already this screen's one primary.
                    <Button variant="outline" onClick={addRow}>
                      Add a row
                    </Button>
                  }
                />
              }
            >
              {(rows) => (
                <ul aria-label="Rows" className="divide-y rounded-xl border bg-card shadow-elevated">
                  {rows.map((collection) => (
                    <RowCard
                      key={collection.id}
                      collection={collection}
                      users={users}
                      onEdit={() => navigate(`/rows/${collection.id}`)}
                    />
                  ))}
                </ul>
              )}
            </QueryBoundary>
          </>
        )}
      </QueryBoundary>
    </div>
  );
}
