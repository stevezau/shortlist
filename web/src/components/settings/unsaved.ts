import { createContext, useContext, useEffect, useId } from "react";

/** How a card tells the Settings page it holds changes that leaving would lose. A no-op anywhere else. */
export const UnsavedContext = createContext<(id: string, unsaved: boolean) => void>(() => {});

export function useReportUnsaved(unsaved: boolean) {
  const report = useContext(UnsavedContext);
  const id = useId();
  useEffect(() => {
    if (!unsaved) return;
    report(id, true);
    return () => report(id, false);
  }, [id, report, unsaved]);
}
