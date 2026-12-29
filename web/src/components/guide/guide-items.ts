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
  text: "Connect Radarr, Sonarr or Overseerr. People add a title to their Plex Watchlist and it lands in your list to approve.",
  action: "Set up requests",
  to: "/settings/requests#requests",
};

export const AI_ITEM: GuideItem = {
  id: "ai",
  title: "Connect an AI",
  text: "Ask Shortlist questions in plain words, and describe a row instead of setting it up.",
  action: "Connect an AI",
  to: "/settings/connections#connections-ai",
};
