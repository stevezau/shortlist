import { placementColumns } from "@/lib/rows/placement";
import type { Placement } from "@/lib/types";

/**
 * Who sees the row where, in two columns: a person who gets it, and the owner. The toggles below
 * decide it; this reads them back as what each side ends up looking at.
 */
export function PlacementSeen({
  placement,
  placementFriends,
  isShared,
  personName,
}: {
  placement: Placement;
  placementFriends: Placement;
  isShared: boolean;
  /** A person the row reaches, to name the left column; null names the group instead. */
  personName: string | null;
}) {
  const { theirs, yours } = placementColumns(placement, placementFriends, isShared);
  return (
    <div className="grid divide-y rounded-lg border md:grid-cols-2 md:divide-x md:divide-y-0">
      <div className="space-y-1 p-4">
        <p className="text-sm font-medium text-muted-foreground">
          {personName ? `What ${personName} sees` : "What the people who get it see"}
        </p>
        <p className="text-sm">{theirs}</p>
      </div>
      <div className="space-y-1 p-4">
        <p className="text-sm font-medium text-muted-foreground">What you see (owner)</p>
        <p className="text-sm">{yours}</p>
      </div>
    </div>
  );
}
