import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { PosterField } from "@/components/rows/fields/poster-field";
import type * as ApiModule from "@/lib/api";
import { queryKeys } from "@/lib/queries";
import type { PosterInput } from "@/lib/types";

const getImageProvider = vi.fn(() =>
  Promise.resolve({
    capable: false,
    provider: "anthropic",
    reason: "no images here",
  }),
);

const uploadPosterImage = vi.fn();
const deletePosterImage = vi.fn();
const previewPoster = vi.fn();

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      getImageProvider: () => getImageProvider(),
      uploadPosterImage: (id: number, file: File) => uploadPosterImage(id, file),
      deletePosterImage: (id: number) => deletePosterImage(id),
      previewPoster: (id: number, body: PosterInput) => previewPoster(id, body),
      posterImageUrl: (id: number) => `/img/${id}`,
    },
  };
});

function renderField(
  poster: Partial<PosterInput>,
  collectionId: number | null = 1,
  seasonal = false,
  themed = false,
) {
  const value: PosterInput = {
    mode: "",
    title: "",
    subtitle: "",
    style: "",
    ...poster,
  };
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <PosterField
        value={value}
        onChange={() => {}}
        collectionId={collectionId}
        hasImage={false}
        seasonal={seasonal}
        themed={themed}
      />
    </QueryClientProvider>,
  );
  return client;
}

describe("PosterField", () => {
  it("offers all four poster sources", () => {
    renderField({});
    expect(screen.getByText("Plex default")).toBeInTheDocument();
    expect(screen.getByText("Upload")).toBeInTheDocument();
    expect(screen.getByText("Text")).toBeInTheDocument();
    expect(screen.getByText("AI image")).toBeInTheDocument();
  });

  it("shows the text fields for the built-in text poster (no provider gate)", async () => {
    const client = renderField({ mode: "text" });
    // The warning can only appear once the provider has answered that it can't make images.
    await waitFor(() => expect(client.getQueryState(queryKeys.imageProvider)?.status).toBe("success"));

    expect(screen.getByLabelText("Title text")).toBeInTheDocument();
    expect(screen.getByLabelText("Art style")).toBeInTheDocument();
    expect(screen.queryByText(/no images here/)).not.toBeInTheDocument();
  });

  it("lists the season placeholders beside a seasonal row's poster text", () => {
    // The poster's text is filled with the season just as the name is, so a hint that leaves them out
    // hides the one thing a seasonal poster most wants to say.
    renderField({ mode: "text" }, 1, true);
    expect(screen.getByText("{season}")).toBeInTheDocument();
  });

  it("does not offer the season placeholders on an ordinary row's poster", () => {
    renderField({ mode: "text" });
    expect(screen.queryByText("{season}")).toBeNull();
  });

  it("lists the theme placeholders beside an AI row's poster text", () => {
    renderField({ mode: "text" }, 1, false, true);
    expect(screen.getByText("{theme}")).toBeInTheDocument();
    expect(screen.getByText("{theme_emoji}")).toBeInTheDocument();
  });

  it("does not offer the theme placeholders on an ordinary row's poster", () => {
    renderField({ mode: "text" });
    expect(screen.queryByText("{theme}")).toBeNull();
  });

  it("says what Art style does on a Text poster, without offering art styles", () => {
    renderField({ mode: "text" });

    expect(screen.getByLabelText("Art style")).toHaveAccessibleDescription("On a Text poster this only changes the colours.");
    expect(screen.getByLabelText("Art style")).not.toHaveAttribute("placeholder");
  });

  it("keeps the art-style examples for an AI image", () => {
    renderField({ mode: "ai" });

    expect(screen.getByLabelText("Art style")).toHaveAttribute("placeholder", expect.stringContaining("painterly"));
    expect(screen.queryByText(/only changes the colours/)).not.toBeInTheDocument();
  });

  it("tells a brand-new row to save first before uploading", () => {
    renderField({ mode: "upload" }, null);
    expect(screen.getByText(/save the row first/i)).toBeInTheDocument();
  });

  it("surfaces the provider gate only for AI when it can't make images", async () => {
    renderField({ mode: "ai" });
    expect(await screen.findByText(/no images here/)).toBeInTheDocument();
  });
});

describe("PosterField image writes", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    URL.createObjectURL = vi.fn(() => "blob:preview");
    URL.revokeObjectURL = vi.fn();
  });

  const file = new File(["x"], "poster.png", { type: "image/png" });

  /** The field with a live draft, as the row editor holds it. */
  function renderDraft({ mode, hasImage }: { mode: PosterInput["mode"]; hasImage: boolean }) {
    const onChange = vi.fn();
    function Draft() {
      const [value, setValue] = useState<PosterInput>({ mode, title: "", subtitle: "", style: "" });
      return (
        <PosterField
          value={value}
          onChange={(next) => {
            onChange(next);
            setValue(next);
          }}
          collectionId={1}
          hasImage={hasImage}
        />
      );
    }
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidate = vi.spyOn(client, "invalidateQueries");
    const { container } = render(
      <QueryClientProvider client={client}>
        <Draft />
      </QueryClientProvider>,
    );
    return { onChange, invalidate, picker: () => container.querySelector<HTMLInputElement>("input[type=file]")! };
  }

  it("shows an uploaded image and has the row list read again", async () => {
    uploadPosterImage.mockResolvedValue({ ok: true, mode: "upload" });
    const { picker, invalidate } = renderDraft({ mode: "upload", hasImage: false });

    await userEvent.upload(picker(), file);

    expect(await screen.findByRole("img", { name: "Current row poster" })).toBeInTheDocument();
    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: ["collections"] }));
  });

  it("returns the draft to Plex's own artwork once the image is removed", async () => {
    deletePosterImage.mockResolvedValue(undefined);
    const { onChange, invalidate } = renderDraft({ mode: "upload", hasImage: true });

    await userEvent.click(screen.getByRole("button", { name: "Remove" }));

    await waitFor(() => expect(onChange).toHaveBeenCalledWith(expect.objectContaining({ mode: "" })));
    expect(screen.queryByRole("img")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Remove" })).not.toBeInTheDocument();
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["collections"] });
  });

  it("keeps what was typed while an image was uploading", async () => {
    let finish = () => {};
    uploadPosterImage.mockReturnValue(new Promise<void>((resolve) => (finish = resolve)));
    const { picker, onChange } = renderDraft({ mode: "upload", hasImage: false });
    await userEvent.upload(picker(), file);

    await userEvent.click(screen.getByRole("button", { name: "Text" }));
    await userEvent.type(screen.getByLabelText("Title text"), "Weekend");
    await act(async () => finish());

    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ title: "Weekend", mode: "upload" }));
  });

  it("holds both buttons while an image is being removed, and says Remove changes Plex", async () => {
    deletePosterImage.mockReturnValue(new Promise(() => {}));
    renderDraft({ mode: "upload", hasImage: true });
    expect(screen.getByText(/Remove changes Plex straight away/)).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Remove" }));

    expect(screen.getByRole("button", { name: "Remove" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Replace image" })).toBeDisabled();
  });

  it("says when an upload fails", async () => {
    uploadPosterImage.mockRejectedValue(new Error("boom"));
    const { picker } = renderDraft({ mode: "upload", hasImage: false });

    await userEvent.upload(picker(), file);

    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't upload that image.");
  });

  it("keeps the image and says so when removing it fails", async () => {
    deletePosterImage.mockRejectedValue(new Error("boom"));
    renderDraft({ mode: "upload", hasImage: true });

    await userEvent.click(screen.getByRole("button", { name: "Remove" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't remove that image.");
    expect(screen.getByRole("img", { name: "Current row poster" })).toBeInTheDocument();
  });

  it("shows the preview the server draws", async () => {
    previewPoster.mockResolvedValue(new Blob());
    renderDraft({ mode: "text", hasImage: false });

    await userEvent.click(screen.getByRole("button", { name: "Preview" }));

    expect(await screen.findByRole("img", { name: "Generated poster preview" })).toHaveAttribute("src", "blob:preview");
  });

  it("says when a preview fails", async () => {
    previewPoster.mockRejectedValue(new Error("boom"));
    renderDraft({ mode: "text", hasImage: false });

    await userEvent.click(screen.getByRole("button", { name: "Preview" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't generate a preview.");
  });
});
