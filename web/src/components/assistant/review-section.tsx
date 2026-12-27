/** One headed list of the server's plain-English lines. */
function ReviewSection({
  title,
  lines,
  empty,
  as: Heading = "h2",
}: {
  title: string;
  lines: string[];
  empty: string;
  as?: "h2" | "h4";
}) {
  return (
    <section className="space-y-2">
      <Heading className="text-sm font-semibold">{title}</Heading>
      {lines.length ? (
        <ul className="divide-y border-y text-sm">
          {lines.map((line, index) => (
            <li key={`${index}-${line}`} className="py-2.5 [overflow-wrap:anywhere]">
              {line}
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-sm text-muted-foreground">{empty}</p>
      )}
    </section>
  );
}

/** The three lists every prepared change is reviewed by. */
export function ReviewSections({
  lines,
  as,
}: {
  lines: { change: string[]; access: string[]; after: string[] };
  as?: "h2" | "h4";
}) {
  return (
    <>
      <ReviewSection as={as} title="What will change" lines={lines.change} empty="No saved settings or rows change." />
      <ReviewSection as={as} title="What it can touch" lines={lines.access} empty="Nothing beyond this change." />
      <ReviewSection as={as} title="What happens next" lines={lines.after} empty="Nothing else happens." />
    </>
  );
}
