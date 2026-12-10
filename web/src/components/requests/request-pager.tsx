import { Button } from "@/components/ui/button";
import { PAGE_SIZES } from "@/lib/request-page-size";

/**
 * "101 to 200 of 1,539", Previous and Next, and the page size. Hidden while everything fits on the
 * smallest page.
 */
export function RequestPager({
  total,
  offset,
  shown,
  pageSize,
  onPrevious,
  onNext,
  onPageSize,
}: {
  total: number;
  offset: number;
  /** How many titles are on this page. */
  shown: number;
  pageSize: number;
  onPrevious: () => void;
  onNext: () => void;
  onPageSize: (size: number) => void;
}) {
  if (total <= PAGE_SIZES[0]) return null;
  const first = shown === 0 ? 0 : offset + 1;
  const last = offset + shown;
  return (
    <nav aria-label="Pages" className="flex flex-wrap items-center justify-between gap-3 text-sm">
      <p className="text-muted-foreground tabular-nums">
        {first.toLocaleString()} to {last.toLocaleString()} of {total.toLocaleString()}
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <label className="flex items-center gap-2 text-muted-foreground">
          Per page
          <select
            value={pageSize}
            onChange={(e) => onPageSize(Number(e.target.value))}
            className="h-9 rounded-md border bg-background px-2 text-sm text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            {PAGE_SIZES.map((size) => (
              <option key={size} value={size}>
                {size}
              </option>
            ))}
          </select>
        </label>
        <Button variant="outline" size="sm" disabled={offset === 0} onClick={onPrevious}>
          Previous
        </Button>
        <Button variant="outline" size="sm" disabled={offset + shown >= total} onClick={onNext}>
          Next
        </Button>
      </div>
    </nav>
  );
}
