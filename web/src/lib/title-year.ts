interface Titled {
  title: string;
  year?: number | null;
}

/** The year to show beside a title, or null when there is none or Plex's name for it has it, as in "V (2009)". */
export function yearBeside({ title, year }: Titled): number | null {
  return year && !title.trimEnd().endsWith(`(${year})`) ? year : null;
}

/** "Heat (1995)", with the year once. */
export function withYear(titled: Titled): string {
  const year = yearBeside(titled);
  return year ? `${titled.title} (${year})` : titled.title;
}
