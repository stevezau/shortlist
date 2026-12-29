// The poster's own text has no emoji: the server's font can't draw them.
const EMOJI = /[\p{Extended_Pictographic}\u{FE0F}\u{200D}]/gu;

/** A small drawing of the text poster a row gets: a bar, the row's name and whose it is. */
export function RowPosterPreview({ title, person }: { title: string; person: string }) {
  return (
    <div
      aria-hidden="true"
      data-testid="row-poster"
      className="flex aspect-[2/3] w-14 shrink-0 flex-col items-center justify-end gap-1 overflow-hidden rounded-md border bg-gradient-to-b from-raised to-background p-1.5 pb-3 text-center"
    >
      <span className="h-0.5 w-4 bg-foreground" />
      <span className="line-clamp-4 text-[0.55rem] font-medium leading-tight">{title.replace(EMOJI, "").trim()}</span>
      {person && <span className="w-full truncate text-[0.5rem] text-muted-foreground">{person}</span>}
    </div>
  );
}
