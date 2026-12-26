/** Web search and AI matches ask about one watched title at a time, which is not seasonal, so a seasonal row
 *  drops them (`rows.settings.effective_row_sources`). Shared so the editor and the row badges agree on it. */
export function withoutWebSearchWhenSeasonal(
  sources: readonly string[],
  seasons: readonly string[],
): readonly string[] {
  return seasons.length > 0 ? sources.filter((source) => source !== "llm_web" && source !== "ai_similar") : sources;
}
