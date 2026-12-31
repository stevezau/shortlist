import { useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useEffect, useRef, useState } from "react";

import { ChoiceCard } from "@/components/ai/choice-card";
import { Segmented } from "@/components/fields/segmented";
import { MutationAlert } from "@/components/mutation-alert";
import { Field } from "@/components/settings/email-account";
import type { Form, SetField } from "@/components/settings/email-form";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { api } from "@/lib/api";
import { queryKeys } from "@/lib/queries";

/** What the colour box shows while the button has the standard colour. */
const STANDARD_BUTTON = "#f5b722";
const STANDARD_REQUEST = { light: "#2b2b31", dark: "#45454c" };

/**
 * The email's own image, a banner or a logo. Choosing or removing one is saved at once, like a row's poster; where it
 * sits is saved with the rest of the form.
 */
function EmailImage({
  version,
  form,
  set,
  onImageChanged,
}: {
  version: string | null;
  form: Form;
  set: SetField;
  /** The server has dropped the web address, which named the old picture. */
  onImageChanged: () => void;
}) {
  const queryClient = useQueryClient();
  const fileRef = useRef<HTMLInputElement>(null);
  const chooseRef = useRef<HTMLButtonElement>(null);
  const [busy, setBusy] = useState<"upload" | "remove" | null>(null);
  const [failed, setFailed] = useState<{ error: unknown; fallback: string } | null>(null);

  // Remove goes with the image, so the keyboard moves to the button that stays, once it can take it.
  const refocus = useRef(false);
  useEffect(() => {
    if (busy || !refocus.current) return;
    refocus.current = false;
    chooseRef.current?.focus();
  }, [busy]);

  const change = async (busyWith: "upload" | "remove", work: () => Promise<unknown>, fallback: string) => {
    setBusy(busyWith);
    setFailed(null);
    try {
      await work();
      onImageChanged();
      // The status says whether there is one, and the preview shows it.
      await queryClient.invalidateQueries({ queryKey: queryKeys.email });
      refocus.current = busyWith === "remove";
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
    <div className="space-y-5">
      <div className="space-y-2">
        <p className="text-sm font-medium">Image</p>
        {version && (
          <img
            src={api.emailImageUrl(version)}
            alt="The email’s image"
            className="max-h-24 max-w-full rounded-md border object-contain"
          />
        )}
        <div className="flex flex-wrap items-center gap-2">
          <input
            ref={fileRef}
            type="file"
            accept="image/*"
            className="hidden"
            aria-label="Image for the email"
            onChange={onFile}
          />
          <Button
            ref={chooseRef}
            type="button"
            variant="outline"
            size="sm"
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
              size="sm"
              loading={busy === "remove"}
              disabled={busy === "upload"}
              onClick={() => void change("remove", api.deleteEmailImage, "Couldn’t remove that image.")}
            >
              Remove
            </Button>
          )}
        </div>
        <p className="text-sm text-muted-foreground">
          A banner or a logo. JPG or PNG, up to 8&nbsp;MB.
          {form.templateMode === "own" && (
            <>
              {" "}
              Your template shows it where it says <span className="whitespace-nowrap font-mono text-xs">{"{{ banner }}"}</span>.
            </>
          )}
        </p>
        {failed && <MutationAlert error={failed.error} fallback={failed.fallback} />}
      </div>
      {version && form.templateMode === "standard" && (
        <Segmented<Form["imagePosition"]>
          legend="Where the image sits"
          value={form.imagePosition}
          options={[
            { value: "full", label: "Full width" },
            { value: "left", label: "Left" },
            { value: "center", label: "Centre" },
            { value: "right", label: "Right" },
          ]}
          onChange={(value) => set("imagePosition", value)}
        />
      )}
      {version && (
        <Field id="email-image-url" label="Web address of this image (optional)">
          <Input
            id="email-image-url"
            type="url"
            value={form.imageUrl}
            placeholder="https://example.com/banner.jpg"
            aria-describedby="email-image-url-hint"
            onChange={(event) => set("imageUrl", event.target.value)}
          />
          <p id="email-image-url-hint" className="text-sm text-muted-foreground">
            Fill this in if the image shows late in some mail apps.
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
  const box = useRef<HTMLInputElement>(null);
  return (
    <Field id={id} label={label}>
      <div className="flex flex-wrap items-center gap-2">
        <input
          ref={box}
          id={id}
          type="color"
          value={value || standard}
          className="h-9 w-14 cursor-pointer rounded-md border border-input bg-transparent p-1"
          onChange={(event) => onChange(event.target.value)}
        />
        {value && (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            aria-label={`${label}: use the standard colour`}
            onClick={() => {
              onChange("");
              // This button goes with the chosen colour.
              box.current?.focus();
            }}
          >
            Use the standard colour
          </Button>
        )}
      </div>
    </Field>
  );
}

/** Settings, Email, "Look": the standard design's style and colours or the owner's own template, and the image. */
export function EmailDesign({
  form,
  set,
  imageVersion,
  onImageChanged,
  onMode,
  own,
}: {
  form: Form;
  set: SetField;
  imageVersion: string | null;
  onImageChanged: () => void;
  onMode: (mode: Form["templateMode"]) => void;
  /** The template's editor, shown while the owner's own template is chosen. */
  own?: ReactNode;
}) {
  return (
    <div className="divide-y">
      <div role="radiogroup" aria-label="Design" className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,14rem),1fr))] gap-3 p-4 sm:px-5">
        <ChoiceCard
          name="email-design"
          title="Standard"
          description="Pick the style, colours and image."
          checked={form.templateMode === "standard"}
          onChoose={() => onMode("standard")}
        />
        <ChoiceCard
          name="email-design"
          title="Own template"
          description="Change anything, with AI or in the HTML."
          checked={form.templateMode === "own"}
          onChoose={() => onMode("own")}
        />
      </div>
      {form.templateMode === "own" ? (
        own
      ) : (
        <div className="space-y-5 p-4 sm:px-5">
          <Segmented<Form["style"]>
            legend="Style"
            value={form.style}
            options={[
              { value: "light", label: "Light" },
              { value: "dark", label: "Dark" },
            ]}
            onChange={(value) => set("style", value)}
          />
          <div className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,14rem),1fr))] gap-5">
            <ColorField
              id="email-button-color"
              label="Watch button"
              value={form.buttonColor}
              standard={STANDARD_BUTTON}
              onChange={(value) => set("buttonColor", value)}
            />
            <ColorField
              id="email-request-button-color"
              label="Request button"
              value={form.requestButtonColor}
              standard={STANDARD_REQUEST[form.style]}
              onChange={(value) => set("requestButtonColor", value)}
            />
          </div>
        </div>
      )}
      <div className="p-4 sm:px-5">
        <EmailImage version={imageVersion} form={form} set={set} onImageChanged={onImageChanged} />
      </div>
    </div>
  );
}
