import { SECURITY_POLICY_URL } from "@/lib/support";

/** Where a privacy or security problem goes, for a line of text beside something that is public. */
export function PrivateReportLink() {
  return (
    <a
      href={SECURITY_POLICY_URL}
      target="_blank"
      rel="noopener noreferrer"
      className="font-medium text-foreground underline underline-offset-4 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
    >
      Report it privately
    </a>
  );
}
