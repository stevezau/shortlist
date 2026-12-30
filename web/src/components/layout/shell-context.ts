import { useOutletContext } from "react-router";

/** What the shell lends the page inside it. */
export interface ShellContext {
  /** Opens Ask Shortlist and asks ``question`` there. An empty one only opens it. */
  askAbout: (question: string) => void;
}

/** Null for a page shown outside the shell. */
export function useShell(): ShellContext | null {
  return useOutletContext<ShellContext | null>() ?? null;
}
