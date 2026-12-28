import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ChatGptCard } from "@/components/settings/chatgpt-card";
import { ApiError } from "@/lib/api";
import type * as ApiModule from "@/lib/api";
import type { ChatGptStatus } from "@/lib/types";

const api = vi.hoisted(() => ({
  getChatGpt: vi.fn(),
  startChatGptSignIn: vi.fn(),
  finishChatGptSignIn: vi.fn(),
  signOutChatGpt: vi.fn(),
  forgetChatGpt: vi.fn(),
  saveChatGpt: vi.fn(),
  getChatGptModels: vi.fn(),
  testChatGpt: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => ({ ...(await importOriginal<typeof ApiModule>()), api }));

const CALLBACK = "http://127.0.0.1:47899/auth/callback";
const URL_TO_OPEN = `https://auth.openai.com/api/accounts/authorize?redirect_uri=${encodeURIComponent(CALLBACK)}&state=abc`;
const ADDRESS = `${CALLBACK}?code=xyz&state=abc`;

const status = (over: Partial<ChatGptStatus> = {}): ChatGptStatus => ({
  status: "signed_out",
  email: "",
  model: "",
  background: false,
  ...over,
});
const connected = status({ status: "connected", email: "sarah@example.com" });

function renderCard() {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ChatGptCard />
    </QueryClientProvider>,
  );
}

describe("ChatGptCard", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    api.getChatGpt.mockResolvedValue(status());
    api.getChatGptModels.mockResolvedValue([{ slug: "model-a", display_name: "Model A" }]);
    api.startChatGptSignIn.mockResolvedValue({ url: URL_TO_OPEN });
  });
  afterEach(() => vi.restoreAllMocks());

  it("signs in as soon as the address is pasted, and says so once", async () => {
    const user = userEvent.setup();
    api.finishChatGptSignIn.mockImplementation(() => {
      api.getChatGpt.mockResolvedValue(connected);
      return Promise.resolve({ ...connected, first_time: true });
    });
    renderCard();

    await user.click(await screen.findByRole("button", { name: "Continue with ChatGPT" }));
    expect(await screen.findByRole("link", { name: "Open ChatGPT" })).toHaveAttribute("href", URL_TO_OPEN);
    await user.click(screen.getByRole("textbox", { name: "Paste the address here within 10 minutes." }));
    await user.paste(`${ADDRESS}\n`);

    expect(await screen.findByText("You’re using your ChatGPT plan")).toBeInTheDocument();
    expect(api.finishChatGptSignIn.mock.calls[0]?.[0]).toBe(ADDRESS);
    await user.click(screen.getByRole("button", { name: "Got it" }));
    expect(screen.queryByText("You’re using your ChatGPT plan")).not.toBeInTheDocument();
  });

  it("says what the sign-in ends on before ChatGPT is opened", async () => {
    const user = userEvent.setup();
    const open = vi.spyOn(window, "open").mockReturnValue(null);
    renderCard();

    await user.click(await screen.findByRole("button", { name: "Continue with ChatGPT" }));

    expect(await screen.findByText(/You land on a page that can’t load/)).toBeVisible();
    expect(open).not.toHaveBeenCalled();
  });

  it("signs in with an address that was typed or dropped in", async () => {
    const user = userEvent.setup();
    api.finishChatGptSignIn.mockResolvedValue({ ...connected, first_time: true });
    renderCard();

    await user.click(await screen.findByRole("button", { name: "Continue with ChatGPT" }));
    await user.type(await screen.findByRole("textbox"), ADDRESS);
    expect(api.finishChatGptSignIn).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Finish sign-in" }));

    await waitFor(() => expect(api.finishChatGptSignIn.mock.calls[0]?.[0]).toBe(ADDRESS));
  });

  it("leaves anything else that is pasted for the owner to look at", async () => {
    const user = userEvent.setup();
    renderCard();

    await user.click(await screen.findByRole("button", { name: "Continue with ChatGPT" }));
    await user.click(await screen.findByRole("textbox"));
    await user.paste("https://chatgpt.com/");

    expect(screen.getByRole("textbox")).toHaveValue("https://chatgpt.com/");
    expect(api.finishChatGptSignIn).not.toHaveBeenCalled();
  });

  it("puts the cursor in the box when the owner comes back from ChatGPT, and only then", async () => {
    const user = userEvent.setup();
    renderCard();

    await user.click(await screen.findByRole("button", { name: "Continue with ChatGPT" }));
    const box = await screen.findByRole("textbox");
    act(() => void window.dispatchEvent(new Event("focus")));
    expect(box).not.toHaveFocus();

    await user.click(screen.getByRole("link", { name: "Open ChatGPT" }));
    act(() => void window.dispatchEvent(new Event("focus")));
    expect(box).toHaveFocus();

    act(() => box.blur());
    act(() => void window.dispatchEvent(new Event("focus")));
    expect(box).not.toHaveFocus();
  });

  it("leaves the cursor alone when the owner is typing somewhere else", async () => {
    const user = userEvent.setup();
    renderCard();
    const other = document.body.appendChild(document.createElement("input"));

    await user.click(await screen.findByRole("button", { name: "Continue with ChatGPT" }));
    await user.click(await screen.findByRole("link", { name: "Open ChatGPT" }));
    act(() => other.focus());
    act(() => void window.dispatchEvent(new Event("focus")));

    expect(other).toHaveFocus();
    other.remove();
  });

  it("forgets the trip to ChatGPT when the owner starts again", async () => {
    const user = userEvent.setup();
    renderCard();

    await user.click(await screen.findByRole("button", { name: "Continue with ChatGPT" }));
    await user.click(await screen.findByRole("link", { name: "Open ChatGPT" }));
    await user.click(screen.getByRole("button", { name: "Start again" }));
    const box = await screen.findByRole("textbox");
    act(() => void window.dispatchEvent(new Event("focus")));

    expect(box).not.toHaveFocus();
  });

  it("sends the address once, however often it is pasted", async () => {
    const user = userEvent.setup();
    api.finishChatGptSignIn.mockReturnValue(new Promise(() => undefined));
    renderCard();

    await user.click(await screen.findByRole("button", { name: "Continue with ChatGPT" }));
    await user.click(await screen.findByRole("textbox"));
    await user.paste(ADDRESS);
    await waitFor(() => expect(screen.getByRole("button", { name: "Finish sign-in" })).toBeDisabled());
    await user.paste(ADDRESS);

    expect(api.finishChatGptSignIn).toHaveBeenCalledTimes(1);
  });

  it("shows the server's reason when the address is refused", async () => {
    const user = userEvent.setup();
    api.finishChatGptSignIn.mockRejectedValue(new ApiError(400, "That isn’t the address ChatGPT sent you to."));
    renderCard();

    await user.click(await screen.findByRole("button", { name: "Continue with ChatGPT" }));
    await user.type(await screen.findByRole("textbox"), "http://example.com");
    await user.click(screen.getByRole("button", { name: "Finish sign-in" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("That isn’t the address ChatGPT sent you to.");
  });

  it("leaves scheduled rows unticked until the owner ticks them", async () => {
    const user = userEvent.setup();
    api.getChatGpt.mockResolvedValue(connected);
    api.saveChatGpt.mockResolvedValue({ ...connected, background: true });
    renderCard();

    const box = await screen.findByRole("checkbox", {
      name: "Let scheduled rows for everyone use your ChatGPT plan",
    });
    expect(box).not.toBeChecked();
    await user.click(box);

    await waitFor(() => expect(api.saveChatGpt.mock.calls[0]?.[0]).toEqual({ background: true }));
  });

  it("asks to sign in again when ChatGPT signed the owner out", async () => {
    api.getChatGpt.mockResolvedValue(status({ status: "sign_in_again", email: "sarah@example.com" }));
    renderCard();

    expect(await screen.findByRole("alert")).toHaveTextContent("Sign in again.");
    expect(screen.getByRole("button", { name: "Continue with ChatGPT" })).toBeInTheDocument();
  });

  it("says when ChatGPT didn't confirm the sign-out", async () => {
    const user = userEvent.setup();
    api.getChatGpt.mockResolvedValue(connected);
    api.signOutChatGpt.mockImplementation(() => {
      api.getChatGpt.mockResolvedValue(status());
      return Promise.resolve({ revoked: false });
    });
    renderCard();

    await user.click(await screen.findByRole("button", { name: "Sign out" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("ChatGPT didn’t confirm the sign-out.");
  });
});
