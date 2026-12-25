/**
 * Shown when a write the owner asked for came back as a preview. Safe mode is the `SHORTLIST_DRY_RUN`
 * environment variable and nothing in the app switches it off.
 */
export function SafeModeNotice({ outcome = "changed" }: { outcome?: "changed" | "sent" }) {
  return (
    <p role="status" className="rounded-md border border-dashed p-3 text-sm">
      <strong>Safe mode is on, so nothing was {outcome}.</strong> To run this for real, remove the{" "}
      <code className="font-mono">SHORTLIST_DRY_RUN</code> environment variable and restart Shortlist.
    </p>
  );
}
