import { useEffect } from "react";

/** Called with 1 when a box holds text or an AI answer that leaving would lose, and with -1 once it doesn't.
 *  A count, because several people's Up next can be open at once. Pass a stable function. */
export type ReportUnfinished = (delta: 1 | -1) => void;

export function useReportUnfinished(unfinished: boolean, report: ReportUnfinished) {
  useEffect(() => {
    if (!unfinished) return;
    report(1);
    return () => report(-1);
  }, [unfinished, report]);
}
