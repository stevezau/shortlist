/** The accessible name of a setting's Change / Use default button, from a pattern for the setting's label. */
export const overrideName = (label: RegExp): RegExp => new RegExp(`^(Change|Use default for) .*${label.source}`, "i");
