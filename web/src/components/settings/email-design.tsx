import { useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";

import { Segmented } from "@/components/fields/segmented";
import { MutationAlert } from "@/components/mutation-alert";
import { Field } from "@/components/settings/email-account";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { api } from "@/lib/api";
import { queryKeys } from "@/lib/queries";

export type EmailStyle = "light" | "dark";
export type ImagePosition = "full" | "left" | "center" | "right";
/** What the colour box shows while the button has the standard colour. */
const STANDARD_BUTTON = "#f5b722";
const STANDARD_REQUEST = { light: "#2b2b31", dark: "#45454c" };

/**
 * The email's own image, a banner or a logo. Choosing or removing one is saved at once, like a row's poster; where it
 * sits is saved with the rest of the form.
 */
function EmailImage({
  version,
  position,
  url,
  onPosition,
  onUrl,
}: {
  version: string | null;
  position: ImagePosition;
  url: string;
  onPosition: (position: ImagePosition) => void;
  onUrl: (url: string) => void;
}) {
  const queryClient = useQueryClient();
  const fileRef = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState<"upload" | "remove" | null>(null);
  const [failed, setFailed] = useState<{ error: unknown; fallback: string } | null>(null);

  const change = async (busyWith: "upload" | "remove", work: () => Promise<unknown>, fallback: string) => {
    setBusy(busyWith);
    setFailed(null);
    try {
      await work();
      // The status says whether there is one, and the preview shows it.
      await queryClient.invalidateQueries({ queryKey: queryKeys.email });
    } catch (error) {
      setFailed({ error, fallback });
    } finally {
      setBusy(null);
      if (fileRef.current) fileRef.current.value = ""; // so the same file can be chosen again
    }
  };
  const onFile = (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (file) void change("upload", () => api.uploadEmailImage(file), "Couldn’t upload that image.");
  };

  return (
    <div className="space-y-2">
      <p className="text-sm font-medium">Image</p>
      {version && (
        <img
          src={api.emailImageUrl(version)}
          alt="The email’s image"
          className="max-h-24 max-w-full rounded-md border object-contain"
        />
      )}
      <div className="flex items-center gap-2">
        <input
          ref={fileRef}
          type="file"
          accept="image/*"
          className="hidden"
          aria-label="Image for the email"
          onChange={onFile}
        />
        <Button
          type="button"
          variant="outline"
          loading={busy === "upload"}
          disabled={busy === "remove"}
          onClick={() => fileRef.current?.click()}
        >
          {version ? "Replace image" : "Choose image"}
        </Button>
        {version && (
          <Button
            type="button"
            variant="ghost"
            loading={busy === "remove"}
            disabled={busy === "upload"}
            onClick={() => void change("remove", api.deleteEmailImage, "Couldn’t remove that image.")}
          >
            Remove
          </Button>
        )}
      </div>
      <p className="text-sm text-muted-foreground">
        A banner or a logo at the top of every email. JPG or PNG, up to 8&nbsp;MB. It is saved as soon as you choose it.
      </p>
      {failed && <MutationAlert error={failed.error} fallback={failed.fallback} />}
      {version && (
        <Segmented<ImagePosition>
          legend="Where the image sits"
          value={position}
          options={[
            { value: "full", label: "Full width" },
            { value: "left", label: "Left" },
            { value: "center", label: "Centre" },
            { value: "right", label: "Right" },
          ]}
          onChange={onPosition}
        />
      )}
      {version && (
        <Field id="email-image-url" label="Web address of this image (optional)">
          <Input
            id="email-image-url"
            type="url"
            value={url}
            placeholder="https://example.com/banner.jpg"
            aria-describedby="email-image-url-hint"
            onChange={(event) => onUrl(event.target.value)}
          />
          <p id="email-image-url-hint" className="text-sm text-muted-foreground">
            Without one, the image travels inside each email, and some mail apps show it late. If the same image is
            online, put its https address here and it loads like the posters.
          </p>
        </Field>
      )}
    </div>
  );
}

/** A colour box with a way back to the standard colour, which is saved as "". */
function ColorField({
  id,
  label,
  value,
  standard,
  onChange,
}: {
  id: string;
  label: string;
  value: string;
  /** What the box shows while nothing is chosen. */
  standard: string;
  onChange: (color: string) => void;
}) {
  return (
    <Field id={id} label={label}>
      <div className="flex flex-wrap items-center gap-2">
        <input
          id={id}
          type="color"
          value={value || standard}
          className="h-9 w-14 cursor-pointer rounded-md border border-input bg-transparent p-1"
          onChange={(event) => onChange(event.target.value)}
        />
        {value && (
          <Button type="button" variant="ghost" size="sm" aria-label={`${label}: use the standard colour`} onClick={() => onChange("")}>
            Use the standard colour
          </Button>
        )}
      </div>
    </Field>
  );
}

/** Settings, Email, "Change the design": the style, the button's colour and the image. */
export function EmailDesign({
  style,
  buttonColor,
  imageVersion,
  imagePosition,
  imageUrl,
  requestButtonColor,
  imdbLinks,
  kindLabels,
  descriptions,
  onStyle,
  onButtonColor,
  onImagePosition,
  onImageUrl,
  onRequestButtonColor,
  onImdbLinks,
  onKindLabels,
  onDescriptions,
}: {
  style: EmailStyle;
  /** "" is the standard colour. */
  buttonColor: string;
  imageVersion: string | null;
  imagePosition: ImagePosition;
  /** "" sends the image inside each email. */
  imageUrl: string;
  /** "" is the standard colour. */
  requestButtonColor: string;
  imdbLinks: boolean;
  kindLabels: boolean;
  descriptions: boolean;
  onStyle: (style: EmailStyle) => void;
  onButtonColor: (color: string) => void;
  onImagePosition: (position: ImagePosition) => void;
  onImageUrl: (url: string) => void;
  onRequestButtonColor: (color: string) => void;
  onImdbLinks: (on: boolean) => void;
  onKindLabels: (on: boolean) => void;
  onDescriptions: (on: boolean) => void;
}) {
  return (
    <div className="space-y-5">
      <Segmented<EmailStyle>
        legend="Style"
        value={style}
        options={[
          { value: "light", label: "Light" },
          { value: "dark", label: "Dark" },
        ]}
        onChange={onStyle}
      />
      <div className="grid gap-5 sm:grid-cols-2">
        <ColorField id="email-button-color" label="Button colour" value={buttonColor} standard={STANDARD_BUTTON} onChange={onButtonColor} />
        <ColorField
          id="email-request-button-color"
          label="Request button colour"
          value={requestButtonColor}
          standard={style === "dark" ? STANDARD_REQUEST.dark : STANDARD_REQUEST.light}
          onChange={onRequestButtonColor}
        />
      </div>
      <div className="flex items-center justify-between gap-4">
        <Label htmlFor="email-imdb-links">Link each title to IMDb</Label>
        <Switch id="email-imdb-links" checked={imdbLinks} onCheckedChange={onImdbLinks} />
      </div>
      <div className="flex items-center justify-between gap-4">
        <Label htmlFor="email-kind-labels">Label movies and shows</Label>
        <Switch id="email-kind-labels" checked={kindLabels} onCheckedChange={onKindLabels} />
      </div>
      <div className="flex items-center justify-between gap-4">
        <Label htmlFor="email-descriptions">Say what each title is about</Label>
        <Switch id="email-descriptions" checked={descriptions} onCheckedChange={onDescriptions} />
      </div>
      <EmailImage
        version={imageVersion}
        position={imagePosition}
        url={imageUrl}
        onPosition={onImagePosition}
        onUrl={onImageUrl}
      />
    </div>
  );
}
