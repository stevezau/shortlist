export const PAGE_SIZES = [10, 25, 50, 100, 200] as const;
export const DEFAULT_PAGE_SIZE = 100;

const PAGE_SIZE_KEY = "shortlist.requests.page-size";

/** The page size last chosen in this browser. Storage can be blocked, which leaves the default. */
export function readPageSize(): number {
  try {
    const stored = Number(localStorage.getItem(PAGE_SIZE_KEY));
    return PAGE_SIZES.some((size) => size === stored) ? stored : DEFAULT_PAGE_SIZE;
  } catch {
    return DEFAULT_PAGE_SIZE;
  }
}

export function savePageSize(size: number) {
  try {
    localStorage.setItem(PAGE_SIZE_KEY, String(size));
  } catch {
    // Nothing to remember it in; the choice lasts for the visit.
  }
}
