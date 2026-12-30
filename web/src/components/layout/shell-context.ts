import { useOutletContext } from "react-router";

/** What the shell lends the page inside it. */
export interface ShellContext {
  /** Opens Ask Shortlist and asks ``question`` there. An empty one only opens it. */
  askAbout: (question: string) => void;
}

export function useShell(): ShellContext {
  return useOutletContext<ShellContext>();
}
