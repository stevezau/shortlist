function Lines({ lines, empty }: { lines: string[]; empty: string }) {
  if (!lines.length) return <p className="text-sm text-muted-foreground">{empty}</p>;
  return (
    <ul className="divide-y border-y text-sm">
      {lines.map((line, index) => (
        <li key={`${index}-${line}`} className="py-2.5 [overflow-wrap:anywhere]">
          {line}
        </li>
      ))}
    </ul>
  );
}

/** The three lists every prepared change is reviewed by. `compact` folds away what it can touch. */
export function ReviewSections({
  lines,
  as: Heading = "h2",
  compact = false,
}: {
  lines: { change: string[]; access: string[]; after: string[] };
  as?: "h2" | "h4";
  compact?: boolean;
}) {
  const access = <Lines lines={lines.access} empty="Nothing beyond this change." />;
  return (
    <>
      <section className="space-y-2">
        <Heading className="text-sm font-semibold">What will change</Heading>
        <Lines lines={lines.change} empty="No saved settings or rows change." />
      </section>
      {!compact && (
        <section className="space-y-2">
          <Heading className="text-sm font-semibold">What it can touch</Heading>
          {access}
        </section>
      )}
      <section className="space-y-2">
        <Heading className="text-sm font-semibold">What happens next</Heading>
        <Lines lines={lines.after} empty="Nothing else happens." />
      </section>
      {compact && (
        <details className="space-y-2">
          <summary className="cursor-pointer text-sm font-semibold">What it can touch</summary>
          {access}
        </details>
      )}
    </>
  );
}
