import { AI_ITEM, ASSISTANT_ITEM, REQUESTS_ITEM, ROWS_ITEM } from "@/components/guide/guide-items";
import { Button } from "@/components/ui/button";
import { aiConnected } from "@/lib/plans";
import { usePlans, useSettings } from "@/lib/queries";

/** What to do once the first run is over. Each button finishes setup and goes there. */
export function NextSteps({ onGo, disabled }: { onGo: (to: string) => void; disabled: boolean }) {
  const settings = useSettings();
  const plans = usePlans();
  const needsAi = settings.data && plans.data && !aiConnected(settings.data, plans.data.plan);
  const items = [ROWS_ITEM, REQUESTS_ITEM, ...(needsAi ? [AI_ITEM] : []), ASSISTANT_ITEM];

  return (
    <section aria-labelledby="next-steps" className="space-y-3">
      <div className="space-y-1">
        <h2 id="next-steps" className="font-medium">
          Good things to do next
        </h2>
        <p className="text-sm text-muted-foreground">
          This list stays on your Dashboard, so nothing has to be done now.
        </p>
      </div>
      <ul className="divide-y rounded-xl border bg-card">
        {items.map((item) => (
          <li key={item.id} className="flex flex-col gap-3 p-4 sm:flex-row sm:items-center sm:justify-between">
            <div className="min-w-0 space-y-1">
              <p className="text-sm font-medium">{item.title}</p>
              <p className="text-sm text-muted-foreground">{item.text}</p>
            </div>
            <Button variant="outline" size="sm" className="shrink-0" disabled={disabled} onClick={() => onGo(item.to)}>
              {item.action}
            </Button>
          </li>
        ))}
      </ul>
    </section>
  );
}
