import type { RequestPage } from "@/lib/types";

/** The tab counts of a page of requests, all zero but for the ones given. */
export function requestCounts(some: Partial<RequestPage["counts"]> = {}): RequestPage["counts"] {
  return { pending: 0, asked: 0, suggested: 0, sent: 0, rejected: 0, needs_you: 0, ...some };
}
