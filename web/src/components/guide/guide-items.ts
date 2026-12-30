/** One thing worth doing after setup, as the end of setup and the Dashboard both list it. */
export interface GuideItem {
  /** Kept in `dashboard.guide_hidden`. */
  id: string;
  title: string;
  text: string;
  action: string;
  to: string;
}

export const ROWS_ITEM: GuideItem = {
  id: "rows",
  title: "Make the rows yours",
  text: "Change their names, how many titles they hold, their posters and who gets them.",
  action: "Open Rows",
  to: "/rows",
};

export const REQUESTS_ITEM: GuideItem = {
  id: "requests",
  title: "Let people ask for titles",
  text: "Connect Radarr, Sonarr or Overseerr, and Shortlist can ask for titles people want that you don’t have.",
  action: "Set up requests",
  to: "/settings/requests#requests",
};

export const AI_ITEM: GuideItem = {
  id: "ai",
  title: "Connect an AI",
  text: "Ask questions in plain words, get ideas for rows, and describe a row instead of setting it up.",
  action: "Connect an AI",
  to: "/settings/connections#connections-ai",
};

export const ASSISTANT_ITEM: GuideItem = {
  id: "assistant",
  title: "Manage Shortlist from your AI app",
  text: "Ask Claude Code, Codex or another AI app to add rows, change settings or start a run.",
  action: "Connect an app",
  to: "/assistant-access",
};

export const IDEAS_ITEM: GuideItem = {
  id: "ideas",
  title: "Get ideas for rows from your AI",
  text: "It looks at what people here watch and suggests rows you may not have thought of.",
  action: "Get ideas",
  to: "/rows/suggested",
};
