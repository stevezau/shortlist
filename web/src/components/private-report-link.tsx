import { SECURITY_POLICY_URL } from "@/lib/support";
import { textLinkClass } from "@/lib/text-link";

/** Where a privacy or security problem goes, for a line of text beside something that is public. */
export function PrivateReportLink() {
  return (
    <a
      href={SECURITY_POLICY_URL}
      target="_blank"
      rel="noopener noreferrer"
      className={textLinkClass}
    >
      Report it privately
    </a>
  );
}
