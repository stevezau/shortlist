/** What Shortlist says about each AI plan. The plans themselves, and their names, come from the server. */

import type { Plan, PlanSignIn, Settings } from "@/lib/types";
import { hasCurator } from "@/lib/rows/sources";

interface PlanWords {
  /** Who gets what is asked. */
  company: string;
  /** What the sign-in opens. */
  site: string;
  /** What is downloaded to reach it. */
  program?: string;
  /** The same, for a program whose name says little. */
  programAbout?: string;
  /** Said before signing in. `risk` when using the plan here could cost the owner something. */
  note?: { text: string; risk?: boolean };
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
    note: {
      text: "Anthropic hasn’t approved using a Claude plan in other apps. An API key is the safer choice.",
    },
    usage: "https://claude.ai/settings/usage",
  },
  copilot: {
    company: "GitHub",
    site: "GitHub",
    program: "Copilot CLI",
    note: { text: "Copilot plans include Claude, GPT and Gemini models." },
    usage: "https://github.com/settings/copilot",
  },
  grok: {
    company: "xAI",
    site: "Grok",
    program: "Grok CLI",
    note: { text: "For SuperGrok and X Premium." },
  },
  google: {
    company: "Google",
    site: "Google",
    program: "Antigravity CLI",
    note: {
      text: "Google has suspended accounts that used their plan outside its own apps. Use a spare Google account, or a Gemini API key.",
      risk: true,
    },
  },
};

export function planWords(plan: { id: string; title: string }): PlanWords {
  return WORDS[plan.id] ?? { company: plan.title, site: plan.title };
}

export function signInUnderWay(signIn: PlanSignIn | null | undefined): boolean {
  return signIn != null && signIn.phase !== "done" && signIn.phase !== "failed";
}

/** Whether there is an AI to use: a provider saved, or a plan signed in. */
export function aiConnected(settings: Settings, plan: Plan | null): boolean {
  return hasCurator(settings) || plan?.connected === true;
}
