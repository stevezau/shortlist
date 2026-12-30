/** The apps the AI assistants page can write instructions for. */
export type AssistantAppId = "claude-code" | "codex" | "claude" | "chatgpt" | "other";

export const ASSISTANT_APPS: { id: AssistantAppId; name: string }[] = [
  { id: "claude-code", name: "Claude Code" },
  { id: "codex", name: "Codex" },
  { id: "claude", name: "Claude" },
  { id: "chatgpt", name: "ChatGPT" },
  { id: "other", name: "Another app" },
];

/** What to do with some text: where it goes, and the text. */
export interface PasteStep {
  where: string;
  text: string;
}

/** Connecting a command-line app by signing in through the browser. Null for an app with no command. */
export function signInCommand(app: AssistantAppId, mcpUrl: string): PasteStep | null {
  if (app === "claude-code") {
    return {
      where: "Run these in a terminal on the machine with Claude Code.",
      text: `claude mcp add --transport http --scope user shortlist "${mcpUrl}"\nclaude mcp login shortlist`,
    };
  }
  if (app === "codex") {
    return {
      where: "Run this in a terminal on the machine with Codex.",
      text: `codex mcp add shortlist --url "${mcpUrl}"`,
    };
  }
  return null;
}

/** Connecting a command-line app with a key. Null for an app with no command. */
export function keyCommand(app: AssistantAppId, mcpUrl: string, key: string): PasteStep | null {
  if (app === "claude-code") {
    return {
      where: "Run this in a terminal on the machine with Claude Code.",
      text: `claude mcp add --transport http --scope user shortlist "${mcpUrl}" --header "Authorization: Bearer ${key}"`,
    };
  }
  if (app === "codex") {
    return {
      where: "Add this to ~/.codex/config.toml on the machine with Codex, then restart Codex.",
      text: `[mcp_servers.shortlist]\nurl = "${mcpUrl}"\nhttp_headers = { Authorization = "Bearer ${key}" }`,
    };
  }
  return null;
}
