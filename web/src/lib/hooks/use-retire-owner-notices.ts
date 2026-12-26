import { useMutation, useQueryClient } from "@tanstack/react-query";

import { api } from "@/lib/api";
import { queryKeys } from "@/lib/queries";

/** The bell notification's id. Dismissing THAT clears the alert, nothing more. */
export const OWNER_SHELF_ALERT_ID = "owner-sees-all-rows";

/** This note's own id, deliberately separate from the bell's.
 *
 *  They were one id at first, so that acknowledging the fact anywhere silenced it everywhere. That
 *  was wrong: clearing a bell alert is a light "yep, seen it", while retiring an inline explainer is
 *  a deliberate choice you make once. Coupling them meant one casual bell click permanently deleted
 *  the explanation from the Users page, with no way to bring it back — which is exactly what
 *  happened on a real server within an hour of shipping. */
export const OWNER_SHELF_NOTE_ID = "owner-sees-all-rows-note";

/** Retires the Users note and the bell alert together. */
export function useRetireOwnerNotices() {
  const queryClient = useQueryClient();
  return useMutation({
    // One after the other: the second write reads the dismissed list the first one saved.
    mutationFn: async () => {
      await api.dismissNotification(OWNER_SHELF_NOTE_ID);
      await api.dismissNotification(OWNER_SHELF_ALERT_ID);
    },
    // Also after a failure: the first write may have landed.
    onSettled: () => queryClient.invalidateQueries({ queryKey: queryKeys.notifications }),
  });
}
