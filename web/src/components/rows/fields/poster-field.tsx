import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState } from "react";

import { MutationAlert } from "@/components/mutation-alert";
import { TemplateVarsHint } from "@/components/rows/template-vars-hint";
import { Segmented } from "@/components/fields/segmented";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { api, apiErrorMessage } from "@/lib/api";
import { queryKeys, useImageProvider } from "@/lib/queries";
import type { PosterInput } from "@/lib/types";

/**
 * The row editor's "Poster" section: leave Plex's own artwork alone, upload an image, or generate one
 * from text with the AI provider. The image upload/preview act on a saved row, so for a brand-new row
 * (no id yet) those affordances explain the row must be saved first — the mode + text still save.
 */
export function PosterField({
  value,
  onChange,
  collectionId,
  hasImage,
  storedVersion = "",
  seasonal = false,
  themed = false,
}: {
  value: PosterInput;
  onChange: (poster: PosterInput) => void;
  collectionId: number | null;
  hasImage: boolean;
  /** When the saved upload was stored, so a picture replaced earlier is not served from the cache. */
  storedVersion?: string;
  /** The row follows seasons, so its poster text may carry the season too. */
  seasonal?: boolean;
  /** An AI row, so its poster text may carry its theme too. */
  themed?: boolean;
}) {
  const provider = useImageProvider();
  const queryClient = useQueryClient();
  const fileRef = useRef<HTMLInputElement>(null);
  const captionId = useId();
  const [uploadedNow, setUploadedNow] = useState(false);
  const [replaced, setReplaced] = useState(0);
  const [uploading, setUploading] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [uploadError, setUploadError] = useState<{ error: unknown; fallback: string } | null>(null);
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [previewing, setPreviewing] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);

  useEffect(
    () => () => {
      if (previewUrl) URL.revokeObjectURL(previewUrl);
    },
    [previewUrl],
  );

  // An upload or removal finishes after more typing, so a patch goes onto the draft as it is by then.
  const latest = useRef(value);
  useEffect(() => {
    latest.current = value;
  }, [value]);
  const set = (patch: Partial<PosterInput>) => onChange({ ...latest.current, ...patch });
  const showImage = hasImage || uploadedNow;
  const aiCapable = provider.data?.capable ?? true; // assume capable until we know, to avoid a flash
  const isTextMode = value.mode === "text";
  const isAiMode = value.mode === "ai";
  const previewable =
    collectionId !== null && (isTextMode || (isAiMode && aiCapable));

  // Upload and remove save the row on the server at once, so the draft and the cached row list (where
  // `hasImage` comes from) have to follow, or a later Save writes the old mode back.
  const imageSaved = async (mode: PosterInput["mode"]) => {
    set({ mode });
    setUploadedNow(mode === "upload");
    setReplaced((v) => v + 1);
    await queryClient.invalidateQueries({ queryKey: queryKeys.collections });
  };

  const onFile = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file || collectionId === null) return;
    setUploading(true);
    setUploadError(null);
    try {
      await api.uploadPosterImage(collectionId, file);
      await imageSaved("upload");
    } catch (error) {
      setUploadError({ error, fallback: "Couldn't upload that image." });
    } finally {
      setUploading(false);
      if (fileRef.current) fileRef.current.value = ""; // let the same file be re-picked
    }
  };

  const removeImage = async () => {
    if (collectionId === null) return;
    setUploadError(null);
    setRemoving(true);
    try {
      await api.deletePosterImage(collectionId);
      await imageSaved("");
    } catch (error) {
      setUploadError({ error, fallback: "Couldn't remove that image." });
    } finally {
      setRemoving(false);
    }
  };

  const doPreview = async () => {
    if (collectionId === null) return;
    setPreviewing(true);
    setPreviewError(null);
    try {
      const blob = await api.previewPoster(collectionId, value);
      if (previewUrl) URL.revokeObjectURL(previewUrl);
      setPreviewUrl(URL.createObjectURL(blob));
    } catch (error) {
      setPreviewError(apiErrorMessage(error, "Couldn't generate a preview."));
    } finally {
      setPreviewing(false);
    }
  };

  return (
    <div className="space-y-3 border-t pt-4">
      <p id={captionId} className="text-sm font-medium">
        Poster
      </p>
      <p className="text-sm text-muted-foreground">
        Collection artwork: Plex's own, an upload, or AI-generated.
      </p>
      <Segmented
        value={value.mode || "none"}
        onChange={(mode) =>
          set({ mode: mode === "none" ? "" : (mode as PosterInput["mode"]) })
        }
        ariaLabelledBy={captionId}
        options={[
          { value: "none", label: "Plex default" },
          { value: "upload", label: "Upload" },
          { value: "text", label: "Text" },
          { value: "ai", label: "AI image" },
        ]}
      />

      {value.mode === "upload" &&
        (collectionId === null ? (
          <p className="text-sm text-muted-foreground">
            Save the row first, then upload an image here.
          </p>
        ) : (
          <div className="space-y-3">
            {showImage && (
              <img
                src={api.posterImageUrl(collectionId, `${storedVersion}-${replaced}`)}
                alt="Current row poster"
                className="h-48 w-32 rounded-md border object-cover"
              />
            )}
            <div className="flex items-center gap-2">
              <input
                ref={fileRef}
                type="file"
                accept="image/*"
                className="hidden"
                onChange={onFile}
              />
              <Button
                type="button"
                variant="outline"
                loading={uploading}
                disabled={removing}
                onClick={() => fileRef.current?.click()}
              >
                {showImage ? "Replace image" : "Choose image"}
              </Button>
              {showImage && (
                <Button type="button" variant="ghost" loading={removing} disabled={uploading} onClick={removeImage}>
                  Remove
                </Button>
              )}
            </div>
            <p className="text-sm text-muted-foreground">
              A tall poster (2:3) looks best. JPG or PNG, up to 8&nbsp;MB.
              {showImage && " Remove changes Plex straight away."}
            </p>
            {uploadError && (
              <MutationAlert error={uploadError.error} fallback={uploadError.fallback} />
            )}
          </div>
        ))}

      {(isTextMode || isAiMode) && (
        <div className="space-y-3">
          <p className="text-sm text-muted-foreground">
            {isTextMode
              ? "Your text over a gradient. Built in, no AI needed."
              : "Generated from your text and style (needs an AI provider). Text using {user} or {top_seed} is not sent to it: the AI draws the artwork and Shortlist adds the words."}
          </p>
          {isAiMode && provider.data && !provider.data.capable && (
            // No `text-warning-foreground` here: that token is the near-black ink meant for a SOLID
            // `bg-warning` chip, and on this 5%-tint panel it rendered the whole warning as
            // black-on-black. The border and tint already mark it as a warning — the text keeps the
            // card's own foreground, like the other warning panels in this editor.
            <p className="rounded-md border border-warning/40 bg-warning/5 px-3 py-2 text-sm">
              {provider.data.reason} A <strong>Text</strong> poster needs no AI provider.
            </p>
          )}
          <div className="space-y-2">
            <Label htmlFor="poster-title">Title text</Label>
            <Input
              id="poster-title"
              value={value.title}
              placeholder="e.g. {user}'s Weekend Picks"
              maxLength={120}
              onChange={(event) => set({ title: event.target.value })}
            />
          </div>
          <div className="space-y-2">
            <Label htmlFor="poster-subtitle">Subtitle (optional)</Label>
            <Input
              id="poster-subtitle"
              value={value.subtitle}
              placeholder="e.g. Hand-picked from {library_name}"
              maxLength={120}
              onChange={(event) => set({ subtitle: event.target.value })}
            />
          </div>
          <TemplateVarsHint seasonal={seasonal} themed={themed} />
          <div className="space-y-2">
            <Label htmlFor="poster-style">Art style</Label>
            <Input
              id="poster-style"
              value={value.style}
              placeholder={isAiMode ? "e.g. minimalist neon, painterly, retro VHS" : undefined}
              aria-describedby={isTextMode ? "poster-style-hint" : undefined}
              maxLength={400}
              onChange={(event) => set({ style: event.target.value })}
            />
            {isTextMode && (
              <p id="poster-style-hint" className="text-sm text-muted-foreground">
                On a Text poster this only changes the colours.
              </p>
            )}
          </div>
          <div className="flex items-center gap-3">
            <Button
              type="button"
              variant="outline"
              loading={previewing}
              disabled={!previewable}
              onClick={doPreview}
            >
              Preview
            </Button>
            {collectionId === null && (
              <span className="text-sm text-muted-foreground">
                Save the row first to preview.
              </span>
            )}
          </div>
          <p className="text-sm text-muted-foreground">
            The image is made once and reused until you change the text or
            style.
          </p>
          {previewError && (
            <p role="alert" className="text-sm text-destructive-text">
              {previewError}
            </p>
          )}
          {previewUrl && (
            <img
              src={previewUrl}
              alt="Generated poster preview"
              className="h-48 w-32 rounded-md border object-cover"
            />
          )}
        </div>
      )}
    </div>
  );
}
