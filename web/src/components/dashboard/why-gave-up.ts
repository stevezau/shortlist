/** Mirrors `SETTLING_HOURS` server-side (`report_service`), which owns the rule. */
const SETTLED_AFTER_HOURS = 24;

export const WHY_GAVE_UP = `Films only, counted after ${SETTLED_AFTER_HOURS}h with no further play. The count resets if they come back. Series are not counted.`;
