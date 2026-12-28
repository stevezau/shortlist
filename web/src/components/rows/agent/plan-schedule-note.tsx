import { Link } from "react-router";

import { CONNECTIONS_SETTINGS } from "@/lib/rows/row-kinds";

/** Said where a schedule is chosen: without the owner's consent, a plan only makes a list when someone presses a button. */
export function PlanScheduleNote() {
  return (
    <p className="text-sm text-warning">
      New lists won’t be made on a schedule until you turn on <b>Let scheduled rows for everyone use your ChatGPT plan</b>
      .{" "}
      <Link to={CONNECTIONS_SETTINGS} className="underline underline-offset-2">
        Allow it in Settings
      </Link>
    </p>
  );
}
