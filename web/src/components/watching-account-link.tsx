import { ArrowRight } from "lucide-react";
import { Link } from "react-router";

/**
 * The link from a note about the owner seeing every row to the steps that change it. Reuse it wherever that
 * note appears, so the wording stays the same. The setup wizard can't: every route redirects to /setup until
 * setup is complete.
 */
export function WatchingAccountLink({ className }: { className?: string }) {
  return (
    <Link
      to="/watching-account"
      className={`inline-flex items-center gap-1 font-medium text-foreground underline underline-offset-4 hover:no-underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 ${className ?? ""}`}
    >
      See your options
      <ArrowRight className="h-3 w-3" aria-hidden="true" />
    </Link>
  );
}
