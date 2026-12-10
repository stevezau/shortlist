/** The inbox actions refuse more than this many ids in one request. */
export const ACTION_CHUNK = 1000;

/** How many titles one send request carries, so a long send reports progress and can be stopped. */
export const SEND_BATCH = 25;

export function chunk<T>(items: T[], size: number): T[][] {
  const out: T[][] = [];
  for (let i = 0; i < items.length; i += size) out.push(items.slice(i, i + size));
  return out;
}
