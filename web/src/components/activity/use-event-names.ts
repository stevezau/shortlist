import { useMemo } from "react";

import { themedName } from "@/lib/rows/collections";
import type { NameLookup } from "@/lib/describe-change";
import { useCollections, useUsers } from "@/lib/queries";
import { rowDisplayName } from "@/lib/runs/run-rows";
import { personName, rowUserName } from "@/lib/people/user-names";

/** The display names `describeChange` puts in its sentences, from the rows and people the app already has. */
export function useEventNames(): NameLookup {
  const collections = useCollections();
  const users = useUsers();
  return useMemo<NameLookup>(() => {
    const rows = (collections.data ?? []).map((c) => ({
      ...c,
      shown: rowDisplayName(themedName(c, c.name || c.fallback_name)),
    }));
    const people = (users.data ?? []).map((u) => ({ ...u, shown: personName(u) }));
    const rowBySlug = new Map(rows.map((r) => [r.slug, r.shown]));
    const rowById = new Map(rows.map((r) => [r.id, r.shown]));
    const personBySlug = new Map(people.map((p) => [p.slug, p.shown]));
    const personById = new Map(people.map((p) => [p.id, p.shown]));
    const onRows = new Map(people.map((p) => [p.slug, rowUserName(p)]));
    return {
      row: (slug) => rowBySlug.get(slug) || undefined,
      person: (slug) => personBySlug.get(slug) || undefined,
      personOnRows: (slug) => onRows.get(slug) || undefined,
      rowById: (id) => rowById.get(id) || undefined,
      personById: (id) => personById.get(id) || undefined,
    };
  }, [collections.data, users.data]);
}
