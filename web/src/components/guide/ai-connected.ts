import { aiKind } from "@/lib/providers";
import type { ChatGptStatus, Settings } from "@/lib/types";

/** Whether there is an AI to use: a provider saved, or a ChatGPT plan signed in. */
export function aiConnected(settings: Settings, chatgpt: ChatGptStatus | undefined): boolean {
  return aiKind(settings) !== "none" || chatgpt?.status === "connected";
}
