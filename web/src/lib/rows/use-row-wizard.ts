import { useMutation, useQuery } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";

import { api, ApiError, apiErrorMessage } from "@/lib/api";
import { queryKeys, useRefreshRowsAndSettings, useRun } from "@/lib/queries";
import { toInput } from "@/lib/rows/collections";
import {
  NO_POSTER,
  previewIds,
  SETUP_DEFAULTS,
  shortlistPoster,
  takesSetupDefaults,
  type PlannedRow,
  type PreparedRow,
  type RowId,
} from "@/lib/rows/row-wizard";
import type { Collection, CollectionBody, RunRequest, User } from "@/lib/types";

export function useWizardFacts() {
  // Working these out can read Plex's play log, so a return to the window doesn't ask again.
  return useQuery({ queryKey: queryKeys.wizardFacts, queryFn: () => api.getWizardFacts(), staleTime: 60_000 });
}

interface Made {
  collection: Collection;
  body: string;
}

function rowError(verb: string, title: string, error: unknown): ApiError {
  return new ApiError(
    error instanceof ApiError ? error.status : 0,
    `Couldn’t ${verb} “${title}”. ${apiErrorMessage(error, "Try again.")}`,
  );
}

/** Deletes a row made here; one already gone is fine. One switched on in another tab answers 409, which throws. */
async function drop(id: number): Promise<void> {
  try {
    await api.deleteUnusedCollection(id);
  } catch (error) {
    if (!(error instanceof ApiError && error.status === 404)) throw error;
  }
}

export interface SetupDefaults {
  /** Picked for You's name template, as just saved. */
  pickedName: string;
  posters: boolean;
  /** The rows an earlier visit to this step gave them to. */
  given: readonly number[];
  /** Told every row given them so far, also when a later one fails. */
  onGiven: (ids: number[]) => void;
}

/**
 * Gives a row that is already there what a new one gets: the Picked for You every server starts with, and the
 * rows setup made before the owner came back and changed an answer. A row the owner has set up is left alone.
 */
async function withSetupDefaults(now: Collection, picked: boolean, defaults: SetupDefaults): Promise<Collection> {
  if (!defaults.given.includes(now.id) && !(picked && takesSetupDefaults(now))) return now;
  const poster = defaults.posters
    ? shortlistPoster(picked ? defaults.pickedName : now.name, now.build === "shared")
    : now.poster?.mode && NO_POSTER;
  return api.updateCollection(now.id, {
    name: now.name,
    refresh_days: now.refresh_days ?? SETUP_DEFAULTS.refreshDays,
    ...(poster ? { poster } : {}),
  });
}

/**
 * A dry run, started on request and followed until it ends. The server does one run at a time, so one nobody
 * is waiting for any more is cancelled: on a big server the next would wait minutes for it.
 */
function useDryRun() {
  const wanted = useRef<{ runId: number | null }>({ runId: null });
  const stop = useCallback(() => {
    if (wanted.current.runId !== null) cancelQuietly(wanted.current.runId);
    wanted.current = { runId: null };
  }, []);
  const start = useMutation({
    mutationFn: async (body: RunRequest) => {
      stop();
      const mine = wanted.current;
      const started = await api.startRun(body);
      if (mine === wanted.current) mine.runId = started.run_id;
      else cancelQuietly(started.run_id);
      return started;
    },
  });
  const run = useRun(start.data?.run_id ?? 0, start.data !== undefined);
  const ended = Boolean(run.data?.finished_at);
  useEffect(() => {
    if (ended) wanted.current.runId = null;
  }, [ended]);
  useEffect(() => stop, [stop]);
  const clear = () => {
    stop();
    start.reset();
  };
  return { start, run, clear };
}

/** One that has just ended answers 409, which is fine. */
function cancelQuietly(runId: number) {
  void api.cancelRun(runId).catch(() => undefined);
}

/**
 * The server work behind "Choose your rows". Rows are made switched off, previewed with dry runs, and only
 * switched on by `confirm`. Leaving first deletes the ones made here.
 */
export function useRowWizard() {
  const refresh = useRefreshRowsAndSettings();
  const made = useRef(new Map<RowId, Made>());
  const [madeIds, setMadeIds] = useState<number[]>([]);
  const gone = useRef(false);
  const confirming = useRef(false);
  /** Rows this visit switched on, which a retry still has to run. */
  const switchedOn = useRef(new Set<number>());

  const noteMade = () => setMadeIds([...made.current.values()].map(({ collection }) => collection.id));

  useEffect(() => {
    gone.current = false;
    const rows = made.current;
    return () => {
      gone.current = true;
      if (confirming.current || rows.size === 0) return;
      // Best effort: a row this misses stays switched off, and the next visit offers it.
      const deleted = [...rows.values()].map(({ collection }) => drop(collection.id));
      rows.clear();
      void Promise.allSettled(deleted).then(refresh);
    };
  }, [refresh]);

  const prepare = useMutation({
    mutationFn: async ({ rows, before }: { rows: PlannedRow[]; before?: () => Promise<unknown> }) => {
      await before?.();
      const chosen = rows.filter((row) => !row.removed);
      for (const [id, { collection, body }] of [...made.current]) {
        const row = chosen.find((one) => one.id === id);
        if (row?.body && JSON.stringify(row.body) === body) continue;
        try {
          await drop(collection.id);
        } catch (error) {
          if (error instanceof ApiError && error.status === 409) {
            // It is the owner's now, and the next try finds it among their rows.
            made.current.delete(id);
            noteMade();
          }
          throw rowError("remove", row?.title ?? collection.name, error);
        }
        made.current.delete(id);
        noteMade();
      }
      const prepared: PreparedRow[] = [];
      for (const row of chosen) {
        const known = row.existing ?? made.current.get(row.id)?.collection;
        if (known) {
          prepared.push({ row, collection: known });
          continue;
        }
        if (gone.current) break;
        const body = row.body as CollectionBody;
        let collection: Collection;
        try {
          collection = await api.createCollection({ ...body, enabled: false });
        } catch (error) {
          throw rowError("add", row.title, error);
        }
        // They left while it was being made.
        if (gone.current) {
          await drop(collection.id);
          break;
        }
        made.current.set(row.id, { collection, body: JSON.stringify(body) });
        noteMade();
        prepared.push({ row, collection });
      }
      return prepared;
    },
    onSettled: refresh,
  });

  const confirm = useMutation({
    mutationFn: async ({
      prepared,
      run,
      setupDefaults,
    }: {
      prepared: PreparedRow[];
      run: boolean;
      /** Sent by setup only: nowhere else is a row that already exists changed. */
      setupDefaults?: SetupDefaults;
    }) => {
      confirming.current = true;
      const given = new Set(setupDefaults?.given);
      try {
        // Read again: Picked for You's name may have just been saved.
        const saved = setupDefaults ? await api.listCollections() : [];
        for (const one of prepared) {
          const now = one.row.existing && saved.find((row) => row.id === one.collection.id);
          if (setupDefaults && now) {
            try {
              one.collection = await withSetupDefaults(now, one.row.id === "picked", setupDefaults);
            } catch (error) {
              throw rowError("set up", one.row.title, error);
            }
            if (one.collection !== now) given.add(now.id);
          }
          if (one.collection.enabled) continue;
          try {
            one.collection = await api.updateCollection(one.collection.id, {
              ...toInput(one.collection),
              enabled: true,
            });
          } catch (error) {
            throw rowError("switch on", one.row.title, error);
          }
          switchedOn.current.add(one.collection.id);
          if (!one.row.existing) given.add(one.collection.id);
          made.current.delete(one.row.id);
          noteMade();
        }
        if (!run) return null;
        // Rows that were already on keep their own schedules: adding one row mustn't rebuild the rest.
        const ids = prepared.map((one) => one.collection.id).filter((id) => switchedOn.current.has(id));
        // An empty list would run every row. Naming an AI row makes its first list (`StepFirstRun` relies on it too).
        return ids.length === 0 ? null : (await api.startRun({ collection_ids: ids })).run_id;
      } finally {
        confirming.current = false;
        setupDefaults?.onGiven([...given]);
      }
    },
    onSettled: refresh,
  });

  const own = useDryRun();
  const shared = useDryRun();

  const previewFor = async (prepared: PreparedRow[], person: User | undefined) => {
    const ids = previewIds(prepared).own;
    if (!person || ids.length === 0) return own.clear();
    // The hook holds a failure; the caller only waits for the start.
    await own.start.mutateAsync({ user_ids: [person.id], collection_ids: ids, dry_run: true }).catch(() => undefined);
  };

  const preview = async (prepared: PreparedRow[], person: User | undefined) => {
    shared.clear();
    // The server runs them in the order they arrive, and the shared rows read everyone: one person's come first.
    await previewFor(prepared, person);
    const ids = previewIds(prepared).shared;
    if (ids.length > 0 && !gone.current) shared.start.mutate({ collection_ids: ids, dry_run: true });
  };

  return { madeIds, prepare, confirm, preview, previewFor, own, shared };
}

export type RowWizardState = ReturnType<typeof useRowWizard>;
