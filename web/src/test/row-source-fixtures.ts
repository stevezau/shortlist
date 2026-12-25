import type { RowSources } from "@/lib/types";

/** Overseerr connected and answering, the Arrs not set up: a "Your requests" row can be built. */
export const CONNECTED: RowSources = {
  overseerr: "connected",
  radarr: "off",
  sonarr: "off",
  complete: true,
  problems: [],
  seerr_requests: 7,
  seerr_requesters: 6,
  seerr_linked: 6,
  servers: [],
  tagged_movies: 0,
  tagged_shows: 0,
  people: [],
  tags: [],
};
