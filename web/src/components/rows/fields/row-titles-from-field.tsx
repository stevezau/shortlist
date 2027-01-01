import { RadioCards } from "@/components/rows/fields/row-kind-picker";
import { useNoAi } from "@/lib/queries";
import { TITLES_FROM_LABELS } from "@/lib/rows/titles-from";
import type { CollectionInput } from "@/lib/types";

type Source = CollectionInput["titles_from"];

const DESCRIPTIONS: Record<Source, string> = {
  rows: "What your other rows would have picked for each person, if your server had it.",
  ai: "AI looks up titles to suit each person.",
  both: "AI looks for more when someone has few left.",
};

/** Where a trailer row's titles come from. */
export function RowTitlesFromField({
  value,
  tokens,
  onChange,
}: {
  value: Source;
  /** What the AI has used to find titles for this row. */
  tokens: number;
  onChange: (value: Source) => void;
}) {
  const noAi = useNoAi();
  return (
    <div className="space-y-3 border-t pt-4">
      <p className="text-sm font-medium">Where its titles come from</p>
      <RadioCards
        label="Where its titles come from"
        value={value}
        onChange={onChange}
        options={(["rows", "ai", "both"] as const).map((source) => ({
          value: source,
          title: TITLES_FROM_LABELS[source],
          description: DESCRIPTIONS[source],
          disabledReason: noAi && source !== "rows" ? "This needs an AI." : null,
        }))}
      />
      {tokens > 0 && (
        <p className="text-sm text-muted-foreground">Used {tokens.toLocaleString()} tokens to find titles</p>
      )}
    </div>
  );
}
