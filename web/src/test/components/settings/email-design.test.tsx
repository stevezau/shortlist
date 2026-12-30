import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { EmailDesign } from "@/components/settings/email-design";
import { ApiError } from "@/lib/api";
import type * as Api from "@/lib/api";
import { queryKeys } from "@/lib/queries";

const uploadEmailImage = vi.fn();
const deleteEmailImage = vi.fn();

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof Api>();
  return {
    ...actual,
    api: {
      emailImageUrl: (version: string) => `/api/email/image?v=${version}`,
      uploadEmailImage: (file: File) => uploadEmailImage(file),
      deleteEmailImage: () => deleteEmailImage(),
    },
  };
});

function show(imageVersion: string | null = null, buttonColor = "") {
  const client = new QueryClient();
  const refetched = vi.spyOn(client, "invalidateQueries");
  const onButtonColor = vi.fn();
  const onImagePosition = vi.fn();
  render(
    <QueryClientProvider client={client}>
      <EmailDesign
        style="light"
        buttonColor={buttonColor}
        imageVersion={imageVersion}
        imagePosition="full"
        imageUrl=""
        requestButtonColor=""
        imdbLinks
        kindLabels={false}
        descriptions={false}
        onDescriptions={vi.fn()}
        onKindLabels={vi.fn()}
        onRequestButtonColor={vi.fn()}
        onImdbLinks={vi.fn()}
        onStyle={vi.fn()}
        onButtonColor={onButtonColor}
        onImagePosition={onImagePosition}
        onImageUrl={vi.fn()}
      />
    </QueryClientProvider>,
  );
  return { refetched, onButtonColor, onImagePosition };
}

const picture = new File(["x"], "logo.png", { type: "image/png" });

beforeEach(() => {
  uploadEmailImage.mockReset().mockResolvedValue({ ok: true, image_version: "2" });
  deleteEmailImage.mockReset().mockResolvedValue({ ok: true, image_version: null });
});

describe("Settings, Email: the design", () => {
  it("uploads a chosen image at once and reads the email again", async () => {
    const { refetched } = show();
    expect(screen.queryByRole("img")).not.toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Where the image sits" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Remove" })).not.toBeInTheDocument();

    await userEvent.upload(screen.getByLabelText("Image for the email"), picture);

    expect(uploadEmailImage).toHaveBeenCalledWith(picture);
    expect(refetched).toHaveBeenCalledWith({ queryKey: queryKeys.email });
  });

  it("makes the saved image a banner or a logo on one side", async () => {
    const { onImagePosition } = show("7");
    const where = screen.getByRole("group", { name: "Where the image sits" });
    expect(within(where).getByRole("button", { name: "Full width" })).toHaveAttribute("aria-pressed", "true");

    await userEvent.click(within(where).getByRole("button", { name: "Centre" }));

    expect(onImagePosition).toHaveBeenCalledWith("center");
  });

  it("shows the saved image, and replaces or removes it", async () => {
    const { refetched } = show("7");
    expect(screen.getByRole("img", { name: "The email’s image" })).toHaveAttribute("src", "/api/email/image?v=7");
    expect(screen.getByRole("button", { name: "Replace image" })).toBeVisible();

    await userEvent.click(screen.getByRole("button", { name: "Remove" }));

    expect(deleteEmailImage).toHaveBeenCalled();
    expect(refetched).toHaveBeenCalledWith({ queryKey: queryKeys.email });
  });

  it("says why an image was refused", async () => {
    uploadEmailImage.mockRejectedValue(new ApiError(422, "that file isn't an image we can read"));
    show();
    await userEvent.upload(screen.getByLabelText("Image for the email"), picture);
    expect(await screen.findByText("that file isn't an image we can read")).toBeVisible();
  });

  it("offers the way back to the standard button colour only once one is chosen", async () => {
    show();
    expect(screen.queryByRole("button", { name: "Button colour: use the standard colour" })).not.toBeInTheDocument();
    cleanup();

    const { onButtonColor } = show(null, "#d92b40");
    expect(screen.getByLabelText("Button colour")).toHaveValue("#d92b40");
    await userEvent.click(screen.getByRole("button", { name: "Button colour: use the standard colour" }));
    expect(onButtonColor).toHaveBeenCalledWith("");
  });
});
