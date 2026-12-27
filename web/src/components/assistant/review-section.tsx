/** One headed list of the server's plain-English lines. */
export function ReviewSection({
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
