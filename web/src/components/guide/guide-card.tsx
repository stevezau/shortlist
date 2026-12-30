import { Check } from "lucide-react";
import { Link } from "react-router";

import { AI_ITEM, ASSISTANT_ITEM, IDEAS_ITEM, REQUESTS_ITEM, ROWS_ITEM, type GuideItem } from "@/components/guide/guide-items";
import { MutationAlert } from "@/components/mutation-alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { settingBool } from "@/lib/format";
import { aiConnected } from "@/lib/plans";
import { useAssistantStatus, useCollections, usePlans, useSaveSettings, useSettings, useUsers, useWatchSnapshots } from "@/lib/queries";
import { rowsOnTheSharedShelf } from "@/lib/rows/collections";
import { onlyTheOwner } from "@/lib/rows/placement";
import type { Collection, Plan, Settings, User } from "@/lib/types";

const HIDDEN_KEY = "dashboard.guide_hidden";

type ListedItem = GuideItem & { done: boolean };

const DONE_WHEN_OPENED = [ROWS_ITEM.id, IDEAS_ITEM.id];

function guideItems(
  settings: Settings,
  users: User[],
  rows: Collection[],
  plan: Plan | null,
  watchesElsewhere: boolean,
  /** Null when that could not be read: the item is left out, and the rest of the list still shows. */
  assistants: boolean | null,
): ListedItem[] {
  const ownerHasRows = users.some((user) => user.user_type === "owner" && user.enabled && !user.departed);
  const withAi = aiConnected(settings, plan);
  const items: ListedItem[] = [
    // The card only shows once there has been a first run.
    { id: "build", title: "Build your first rows", text: "", action: "", to: "", done: true },
    { ...AI_ITEM, done: withAi },
    // Nothing tells whether these two are done: pressing their buttons takes them off the list.
    ...(withAi ? [{ ...IDEAS_ITEM, done: false }] : []),
    ...(assistants === null ? [] : [{ ...ASSISTANT_ITEM, done: assistants }]),
    { ...ROWS_ITEM, done: false },
    { ...REQUESTS_ITEM, done: settingBool(settings, "requests.enabled") },
    {
      id: "just-finished",
      title: "Add a row for right after a film",
      text: "“Because you just finished” offers the rest of the series within minutes.",
      action: "Add this row",
      to: "/rows/new?template=because-you-just-finished",
      done: rows.some((row) => row.enabled && row.candidate_sources.includes("just_finished")),
    },
    {
      id: "email",
      title: "Email people their picks",
      text: "A weekly email with new titles for each person. Nobody gets one until you choose who.",
      action: "Set up email",
      to: "/settings/requests#email",
      done: settingBool(settings, "email.enabled"),
    },
  ];
  if (ownerHasRows && !onlyTheOwner(users)) {
    items.push({
      id: "watching",
      title: "Stop seeing everyone’s rows",
      text: "Plex shows the server owner every row. Watch on your watching account and you only see yours.",
      action: "Show me how",
      to: "/watching-account",
      done: watchesElsewhere || rowsOnTheSharedShelf(rows).length === 0,
    });
  }
  return items;
}

/**
 * "Get more from Shortlist" on the Dashboard. Nothing until every read it works from has answered, so an item
 * never shows as undone and then ticks itself. A failed read shows no card, except the AI app's state: that leaves
 * out only its own item.
 */
export function GuideCard() {
  const settings = useSettings();
  const users = useUsers();
  const collections = useCollections();
  const plans = usePlans();
  const copies = useWatchSnapshots();
  const assistants = useAssistantStatus();
  const save = useSaveSettings();
  if (!settings.data || !users.data || !collections.data || !plans.data || !copies.data || assistants.isPending) return null;

  const saved = settings.data[HIDDEN_KEY];
  const hidden = Array.isArray(saved) ? saved.map(String) : [];
  const items = guideItems(
    settings.data,
    users.data,
    collections.data,
    plans.data.plan,
    copies.data.length > 0,
    assistants.data?.enabled ?? null,
  ).filter((item) => !hidden.includes(item.id));
  if (items.every((item) => item.done)) return null;

  const hide = (ids: string[]) => save.mutate({ [HIDDEN_KEY]: [...new Set([...hidden, ...ids])] });

  return (
    <Card>
      <CardContent className="space-y-3 pt-6">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 className="font-medium">Get more from Shortlist</h2>
          <div className="flex items-center gap-3 text-sm text-muted-foreground">
            <span>
              {items.filter((item) => item.done).length} of {items.length} done
            </span>
            <Button
              variant="ghost"
              size="sm"
              disabled={save.isPending}
              onClick={() => hide(items.map((item) => item.id))}
            >
              Hide all
            </Button>
          </div>
        </div>
        {save.isError && <MutationAlert error={save.error} fallback="Couldn’t hide that. Try again." />}
        <ul aria-label="Get more from Shortlist" className="divide-y">
          {items.map((item) => (
            <li key={item.id} className="flex flex-col gap-2 py-3 sm:flex-row sm:items-center sm:justify-between">
              <div className="flex min-w-0 items-start gap-3">
                <span aria-hidden="true" className="grid size-4 shrink-0 place-items-center pt-0.5">
                  {item.done && <Check className="size-4 text-success" />}
                </span>
                <div className="min-w-0 space-y-1">
                  <p className="text-sm font-medium">{item.title}</p>
                  {!item.done && <p className="text-sm text-muted-foreground">{item.text}</p>}
                </div>
              </div>
              {item.done ? (
                <span className="shrink-0 pl-7 text-sm text-muted-foreground sm:pl-0">Done</span>
              ) : (
                <div className="flex shrink-0 items-center gap-2 pl-7 sm:pl-0">
                  <Button variant="outline" size="sm" asChild>
                    <Link to={item.to} onClick={DONE_WHEN_OPENED.includes(item.id) ? () => hide([item.id]) : undefined}>
                      {item.action}
                    </Link>
                  </Button>
                  <Button
                    variant="ghost"
                    size="sm"
                    aria-label={`Hide ${item.title}`}
                    disabled={save.isPending}
                    onClick={() => hide([item.id])}
                  >
                    Hide
                  </Button>
                </div>
              )}
            </li>
          ))}
        </ul>
      </CardContent>
    </Card>
  );
}
