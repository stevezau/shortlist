import type { AssistantGrant } from "@/lib/types";

/** Whether a connection has passed its expiry date. The server then refuses it for anything but disconnecting. */
export function isExpiredGrant(grant: Pick<AssistantGrant, "expires_at">): boolean {
  return Boolean(grant.expires_at && new Date(grant.expires_at) <= new Date());
}
