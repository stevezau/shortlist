import type { EmailTemplateProblem } from "@/lib/types";

/** "Line 12: There is no “titel”.", or the message alone where the server names no line. */
export function problemText({ line, message }: EmailTemplateProblem): string {
  return line === null ? message : `Line ${line}: ${message}`;
}
