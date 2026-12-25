import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { plexAuthUrl, resolveArea, usePlexPin } from "@/lib/auth";

vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof ApiModule>()),
  api: { createPin: vi.fn(), getPin: vi.fn() },
}));

const { api, ApiError } = await import("@/lib/api");
const createPin = vi.mocked(api.createPin);
const getPin = vi.mocked(api.getPin);

const POLL_MS = 2_000;
const TIMEOUT_MS = 5 * 60 * 1000;
const PIN = { id: 42, code: "WXYZ", client_id: "cid" };

/** Advance fake timers inside act so the hook's interval-driven state updates flush. */
async function tick(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

describe("plexAuthUrl", () => {
  it("builds the plex.tv auth-app URL with the client id and code encoded", () => {
    const url = plexAuthUrl("client 1", "AB/CD");
    expect(url).toContain("clientID=client%201");
    expect(url).toContain("code=AB%2FCD");
    expect(url).toContain("product%5D=Shortlist");
  });
});

describe("usePlexPin", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    createPin.mockReset();
    getPin.mockReset();
    vi.stubGlobal(
      "open",
      vi.fn(() => ({ close: vi.fn() })),
    );
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("starts idle and moves to waiting with the code once the pin is created", async () => {
    createPin.mockResolvedValue(PIN);
    getPin.mockResolvedValue({ linked: false });

    const { result } = renderHook(() => usePlexPin());
    expect(result.current.phase).toBe("idle");

    act(() => result.current.start());
    expect(result.current.phase).toBe("waiting");

    await tick(0); // flush createPin → code set, popup opened, polling armed
    expect(result.current.code).toBe("WXYZ");
    expect(result.current.popupBlocked).toBe(false);
    expect(window.open).toHaveBeenCalledOnce();
  });

  it("reaches 'linked' and reports the status when a poll returns linked", async () => {
    createPin.mockResolvedValue(PIN);
    getPin.mockResolvedValue({
      linked: true,
      username: "steve",
      account_id: 7,
    });
    const onLinked = vi.fn();

    const { result } = renderHook(() => usePlexPin(onLinked));
    act(() => result.current.start());
    await tick(0);
    await tick(POLL_MS); // first poll

    expect(result.current.phase).toBe("linked");
    expect(result.current.status).toEqual({
      linked: true,
      username: "steve",
      account_id: 7,
    });
    expect(onLinked).toHaveBeenCalledExactlyOnceWith({
      linked: true,
      username: "steve",
      account_id: 7,
    });
  });

  it("flags a blocked popup so the code-entry fallback can show", async () => {
    createPin.mockResolvedValue(PIN);
    getPin.mockResolvedValue({ linked: false });
    vi.stubGlobal(
      "open",
      vi.fn(() => null),
    ); // browser blocked window.open

    const { result } = renderHook(() => usePlexPin());
    act(() => result.current.start());
    await tick(0);

    expect(result.current.popupBlocked).toBe(true);
    // A blocked popup is not an error — polling continues, the code is shown for manual entry.
    expect(result.current.phase).toBe("waiting");
    expect(result.current.code).toBe("WXYZ");
  });

  it("errors out when the pin never links before the timeout", async () => {
    createPin.mockResolvedValue(PIN);
    getPin.mockResolvedValue({ linked: false });

    const { result } = renderHook(() => usePlexPin());
    act(() => result.current.start());
    await tick(0);
    await tick(TIMEOUT_MS + POLL_MS); // poll past the 5-minute window

    expect(result.current.phase).toBe("error");
    expect(result.current.error).toMatch(/timed out/i);
  });

  it("stops, closes the Plex window and shows the reason when the account is refused", async () => {
    const message = "That Plex account doesn't own this server.";
    createPin.mockResolvedValue(PIN);
    getPin.mockRejectedValue(new ApiError(403, message));
    const close = vi.fn();
    vi.stubGlobal(
      "open",
      vi.fn(() => ({ close })),
    );

    const { result } = renderHook(() => usePlexPin());
    act(() => result.current.start());
    await tick(0);
    await tick(POLL_MS * 3);

    expect(result.current.phase).toBe("error");
    expect(result.current.error).toBe(message);
    expect(getPin).toHaveBeenCalledOnce();
    expect(close).toHaveBeenCalledOnce();
  });

  it("stops and shows the reason when the saved Plex token can't be read", async () => {
    const message = "The saved Plex token can't be read.";
    createPin.mockResolvedValue(PIN);
    getPin.mockRejectedValue(new ApiError(409, message));

    const { result } = renderHook(() => usePlexPin());
    act(() => result.current.start());
    await tick(0);
    await tick(POLL_MS * 3);

    expect(result.current.phase).toBe("error");
    expect(result.current.error).toBe(message);
    expect(getPin).toHaveBeenCalledOnce();
  });

  it("ignores a refusal of the old PIN after the Plex window is reopened", async () => {
    createPin.mockResolvedValue(PIN);
    let refuseOldPin: (error: Error) => void = () => {};
    getPin
      .mockReturnValueOnce(
        new Promise((_, reject) => {
          refuseOldPin = reject;
        }),
      )
      .mockResolvedValue({ linked: true, username: "steve", account_id: 7 });

    const { result } = renderHook(() => usePlexPin());
    act(() => result.current.start());
    await tick(0);
    await tick(POLL_MS); // the old PIN's poll is now in flight

    act(() => result.current.start());
    await tick(0);
    refuseOldPin(new ApiError(403, "That Plex account doesn't own this server."));
    await tick(0);
    expect(result.current.phase).toBe("waiting");

    await tick(POLL_MS);
    expect(result.current.phase).toBe("linked");
  });

  it("polls only the newest PIN when the window is reopened before the first PIN arrives", async () => {
    let answerFirst: (pin: typeof PIN) => void = () => {};
    createPin
      .mockReturnValueOnce(
        new Promise((resolve) => {
          answerFirst = resolve;
        }),
      )
      .mockResolvedValue({ ...PIN, id: 43 });
    getPin.mockResolvedValue({ linked: false });

    const { result } = renderHook(() => usePlexPin());
    act(() => result.current.start());
    act(() => result.current.start());
    answerFirst(PIN);
    await tick(POLL_MS * 2);

    expect(new Set(getPin.mock.calls.map(([id]) => id))).toEqual(new Set([43]));

    // A third attempt is not cut off by the clock of an earlier one.
    await tick(TIMEOUT_MS - POLL_MS * 4);
    act(() => result.current.start());
    await tick(POLL_MS * 5);
    expect(result.current.phase).toBe("waiting");
  });

  it("ignores a failed createPin from an attempt that was replaced", async () => {
    let failFirst: (error: Error) => void = () => {};
    createPin
      .mockReturnValueOnce(
        new Promise((_, reject) => {
          failFirst = reject;
        }),
      )
      .mockResolvedValue(PIN);
    getPin.mockResolvedValue({ linked: false });

    const { result } = renderHook(() => usePlexPin());
    act(() => result.current.start());
    act(() => result.current.start());
    failFirst(new ApiError(500, "Plex is down"));
    await tick(0);

    expect(result.current.phase).toBe("waiting");
  });

  it("does not link from the old PIN's answer after the Plex window is reopened", async () => {
    createPin.mockResolvedValueOnce(PIN).mockResolvedValue({ ...PIN, id: 43 });
    let linkOldPin: (status: { linked: boolean }) => void = () => {};
    getPin
      .mockReturnValueOnce(
        new Promise((resolve) => {
          linkOldPin = resolve;
        }),
      )
      .mockResolvedValue({ linked: false });
    const onLinked = vi.fn();

    const { result } = renderHook(() => usePlexPin(onLinked));
    act(() => result.current.start());
    await tick(0);
    await tick(POLL_MS);
    act(() => result.current.start());
    await tick(0);
    linkOldPin({ linked: true });
    await tick(0);

    expect(result.current.phase).toBe("waiting");
    expect(onLinked).not.toHaveBeenCalled();
  });

  // 0 is what the API client reports for a dropped connection.
  it.each([0, 404, 429, 502, 503])("keeps polling after a passing %i and still links", async (status) => {
    createPin.mockResolvedValue(PIN);
    getPin
      .mockRejectedValueOnce(new ApiError(status, "Try again."))
      .mockResolvedValue({ linked: true, username: "steve", account_id: 7 });

    const { result } = renderHook(() => usePlexPin());
    act(() => result.current.start());
    await tick(0);
    await tick(POLL_MS);
    expect(result.current.phase).toBe("waiting");

    await tick(POLL_MS);
    expect(result.current.phase).toBe("linked");
  });

  it("surfaces a createPin failure as an error phase", async () => {
    createPin.mockRejectedValue(new ApiError(500, "Plex is down"));

    const { result } = renderHook(() => usePlexPin());
    act(() => result.current.start());
    await tick(0);

    expect(result.current.phase).toBe("error");
    expect(result.current.error).toBe("Plex is down");
  });
});

describe("resolveArea (route guards)", () => {
  it("opens the wizard on a fresh install that nobody has claimed", () => {
    // No Plex server linked yet means no token, no users, no history — nothing to protect and
    // nobody to protect it for. Signing in with Plex is not a gate in front of setup; it IS a
    // step of setup, and it is the step that claims the instance.
    expect(resolveArea(false, false, false)).toBe("setup");
  });

  it("sends unauthenticated visitors to login once the instance is claimed", () => {
    expect(resolveArea(false, false, true)).toBe("login");
    expect(resolveArea(false, true, true)).toBe("login");
  });

  it("sends authenticated owners with unfinished setup to the wizard", () => {
    expect(resolveArea(true, false, true)).toBe("setup");
  });

  it("sends fully set-up owners to the app", () => {
    expect(resolveArea(true, true, true)).toBe("app");
  });
});
