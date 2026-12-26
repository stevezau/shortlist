import { apiErrorMessage } from "@/lib/api";
import { themeGuidance, useThemePreview, useThemePrompts } from "@/lib/rows/themes";
import type { CollectionInput, ThemeSaveInput } from "@/lib/types";

/** The API's limit on a brief or a change to a list (`PreviewIn`). */
export const MAX_BRIEF = 1000;

export const THEME_BUILD_FAILED = "Couldn’t reach the AI provider. Check it in Settings, then try again.";

export const themeBuildError = (error: unknown) => apiErrorMessage(error, THEME_BUILD_FAILED);

/**
 * One AI call that writes or adjusts a row's list, with the row's media and instructions. `onSpent`
 * is told the tokens of a call that was really made: a cached answer costs nothing.
 */
export function useThemeBuild({
  input,
  collectionId,
  onSpent,
}: {
  input: Pick<CollectionInput, "media" | "ai_instructions">;
  /** The saved row, or null while a new one is being added. */
  collectionId: number | null;
  onSpent: (tokens: number) => void;
}) {
  const builder = useThemePreview();
  const prompts = useThemePrompts();
  // "Add to the default" is the default's words plus the owner's, so it can't be sent before the default is known.
  const guidanceReady = input.ai_instructions.mode !== "add" || prompts.isSuccess;

  const build = async (
    request: { brief?: string; change?: string; current_theme_id?: number; current_draft?: ThemeSaveInput["draft"] },
    salt?: string,
  ) => {
    const guidance = guidanceReady ? themeGuidance(input.ai_instructions, prompts.data?.guidance ?? "") : "";
    const { preview, cached } = await builder.build(
      { ...request, media: input.media, guidance, ...(collectionId !== null ? { collection_id: collectionId } : {}) },
      salt,
    );
    if (!cached) onSpent(preview.tokens);
    return preview;
  };

  return { build, guidanceReady, isPending: builder.isPending };
}
