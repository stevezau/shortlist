/** What Shortlist says about each AI plan. The plans themselves, and their names, come from the server. */

import type { Plan, PlanSignIn, Settings } from "@/lib/types";
import { hasCurator, usesPlan } from "@/lib/rows/sources";

interface PlanWords {
  /** Who gets what is asked. */
  company: string;
  /** What the sign-in opens. */
  site: string;
  /** What is downloaded to reach it. */
  program?: string;
  /** The same, for a program whose name says little. */
  programAbout?: string;
  /** Said before signing in. */
  note?: string;
  usage?: string;
  /** What the owner must switch on at the company before its page takes a code. */
  turnOn?: { url: string; text: string };
}

const CHATGPT: PlanWords = { company: "OpenAI", site: "ChatGPT", usage: "https://chatgpt.com/settings/usage" };

const WORDS: Record<string, PlanWords> = {
  codex: {
    ...CHATGPT,
    program: "Codex",
    programAbout: "Codex, OpenAI’s own program,",
    turnOn: {
      url: "https://chatgpt.com/#settings/Security",
      text: "Turn on “Enable device code sign-in for Codex” near the bottom of ChatGPT’s security settings, if it isn’t on yet. On a work account, your workspace’s admin does this.",
    },
  },
  chatgpt: CHATGPT,
  claude: {
    company: "Anthropic",
    site: "Claude",
    program: "Claude Code",
    note: "Anthropic hasn’t approved using a Claude plan in other apps. An API key is the safer choice.",
    usage: "https://claude.ai/settings/usage",
  },
  copilot: {
    company: "GitHub",
    site: "GitHub",
    program: "Copilot CLI",
    note: "Copilot plans include Claude, GPT and Gemini models.",
    usage: "https://github.com/settings/copilot",
  },
};

export function planWords(plan: { id: string; title: string }): PlanWords {
  return WORDS[plan.id] ?? { company: plan.title, site: plan.title };
}

export function signInUnderWay(signIn: PlanSignIn | null | undefined): boolean {
  return signIn != null && signIn.phase !== "done" && signIn.phase !== "failed";
}

/** Whether there is an AI to use. A plan in use stops counting once its sign-in has ended. */
export function aiConnected(settings: Settings, plan: Plan | null): boolean {
  return usesPlan(settings) ? plan?.connected === true : hasCurator(settings);
}
