import { ArrowRight } from "lucide-react";
import { Link } from "react-router";

/**
 * The link from a note about the owner seeing every row to the steps that change it: the row editor and the
 * owner note use it, so the wording is the same. The setup wizard can't link there, because every route
 * redirects to /setup until setup is complete.
 */
export function WatchingAccountLink() {
  return (
    <Link
      to="/watching-account"
      className="inline-flex items-center gap-1 font-medium text-foreground underline underline-offset-4 hover:no-underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2"
    >
      See your options
      <ArrowRight className="h-3 w-3" aria-hidden="true" />
    </Link>
  );
}
