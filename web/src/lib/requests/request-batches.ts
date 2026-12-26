/** The inbox actions refuse more than this many ids in one request. A test holds it equal to the server's limit. */
export const ACTION_CHUNK = 1000;

/** How many titles one send request carries, so a long send reports progress and can be stopped. */
export const SEND_BATCH = 25;

export function chunk<T>(items: T[], size: number): T[][] {
  const out: T[][] = [];
  for (let i = 0; i < items.length; i += size) out.push(items.slice(i, i + size));
  return out;
}

/**
 * Runs an inbox action over any number of ids. The server takes at most `ACTION_CHUNK` per request, so
 * a long list goes as several requests one after another, and the lists refresh once, after the last.
 */
export async function inChunks<K extends string>(
  ids: number[],
  action: (ids: number[]) => Promise<Record<K, number>>,
  countKey: K,
): Promise<Record<K, number>> {
  let count = 0;
  for (const part of chunk(ids, ACTION_CHUNK)) {
    count += (await action(part))[countKey];
  }
  return { [countKey]: count } as Record<K, number>;
}

/** Up to this many titles sharing a reason are named one by one. Past it, a send with nothing set up
 *  would repeat the same sentence once for every title in it. */
const NAMED_PER_REASON = 3;

/** Why the server left titles out of a send: every `skipped_*` outcome, with the server's reason. An `error`
 *  is not listed, because that send may have gone through and shows under the sends to check. */
export function skippedLines(outcomes: { title: string; status: string; detail: string }[] | undefined): string[] {
  const titlesByReason = new Map<string, string[]>();
  for (const o of outcomes ?? []) {
    if (!o.status.startsWith("skipped_")) continue;
    titlesByReason.set(o.detail, [...(titlesByReason.get(o.detail) ?? []), o.title]);
  }
  return [...titlesByReason].flatMap(([reason, titles]) =>
    titles.length > NAMED_PER_REASON
      ? [`Skipped ${titles.length} titles: ${reason}`]
      : titles.map((title) => `Skipped ${title}: ${reason}`),
  );
}
