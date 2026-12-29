import { hasCurator } from "@/lib/rows/sources";
import type { ChatGptStatus, Settings } from "@/lib/types";

/** Whether there is an AI to use: a provider saved, or a ChatGPT plan signed in. */
export function aiConnected(settings: Settings, chatgpt: ChatGptStatus | undefined): boolean {
  return hasCurator(settings) || chatgpt?.status === "connected";
}
