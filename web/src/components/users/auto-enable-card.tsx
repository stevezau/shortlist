import { useId } from "react";

import { MutationAlert } from "@/components/mutation-alert";
import { Card } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { settingBool } from "@/lib/format";
import { useSaveSettings, useSettings } from "@/lib/queries";

/** The server-wide `users.auto_enable` switch, saved the moment it is flipped. */
export function AutoEnableCard() {
  const settings = useSettings();
  const save = useSaveSettings();
  const labelId = useId();
  const flip = (on: boolean) => save.mutate({ "users.auto_enable": on });

  return (
    <Card className="mb-4 space-y-2 px-4 py-3">
      <div className="flex items-start justify-between gap-4">
        <div className="min-w-0 space-y-1">
          <p id={labelId} className="font-medium">
            Turn new people on automatically
          </p>
          <p className="max-w-prose text-sm text-muted-foreground">
            People who join from now on get every row set to Everyone.
          </p>
        </div>
        {settings.isPending ? (
          <Skeleton className="h-6 w-11 shrink-0 rounded-full" />
        ) : settings.isError ? null : (
          <Switch
            className="shrink-0"
            checked={settingBool(settings.data, "users.auto_enable")}
            onCheckedChange={flip}
            disabled={save.isPending}
            aria-labelledby={labelId}
          />
        )}
      </div>
      {settings.isError && (
        <MutationAlert
          error={settings.error}
          fallback="Couldn’t read this setting. Try again."
          onRetry={() => void settings.refetch()}
        />
      )}
      {save.isError && (
        <MutationAlert
          error={save.error}
          fallback="Couldn’t save this setting. Try again."
          onRetry={() => save.variables && flip(save.variables["users.auto_enable"] === true)}
        />
      )}
    </Card>
  );
}
