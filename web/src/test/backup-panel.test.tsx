import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { BackupPanel } from "@/components/jobs/backup-panel";
import { ApiError } from "@/lib/api";
import type * as ApiModule from "@/lib/api";
import { formatDate } from "@/lib/format";

const { getBackups, getPendingRestore, restoreBackup, cancelRestore, getSettings, getSchedule } = vi.hoisted(() => ({
  getBackups: vi.fn(),
  getPendingRestore: vi.fn(),
  restoreBackup: vi.fn(),
  cancelRestore: vi.fn(),
  getSettings: vi.fn(),
  getSchedule: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: { ...actual.api, getBackups, getPendingRestore, restoreBackup, cancelRestore, getSettings, getSchedule },
  };
});

const BACKUP = { name: "shortlist_20260913_030000_scheduled.db", size_bytes: 2048, created_at: "2026-09-13T03:00:00Z" };

const restoreButtonName = `Restore the backup from ${formatDate(BACKUP.created_at)}`;

function renderPanel() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <BackupPanel />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return client;
}

describe("BackupPanel — a restore waiting for a restart", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    getBackups.mockResolvedValue([BACKUP]);
    getSettings.mockResolvedValue({});
    getSchedule.mockResolvedValue({ jobs: [], rows: [] });
  });

  it("says a restore is waiting, which backup, and that a restart applies it", async () => {
    getPendingRestore.mockResolvedValue({
      pending: { backup: BACKUP.name, requested_at: "2026-09-14T00:00:00+00:00" },
    });

    renderPanel();

    const waiting = await screen.findByRole("status", { name: /restore waiting/i });
    expect(waiting).toHaveTextContent("20260913_030000_scheduled");
    expect(waiting).toHaveTextContent(/restart the container/i);
    // Dropped a day after it was asked for, and the deadline is a date, not "a day of 3 minutes ago".
    expect(waiting).toHaveTextContent(new Date("2026-09-15T00:00:00+00:00").toLocaleString(undefined, {
      year: "numeric",
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    }));
    expect(waiting).toHaveTextContent(/who can see which rows/i);
    expect(screen.getByRole("button", { name: /cancel the restore/i })).toBeInTheDocument();
  });

  it("cancels it, and the notice goes", async () => {
    getPendingRestore
      .mockResolvedValueOnce({ pending: { backup: BACKUP.name, requested_at: "2026-09-14T00:00:00+00:00" } })
      .mockResolvedValue({ pending: null });
    cancelRestore.mockResolvedValue({ pending: null });

    renderPanel();
    await userEvent.click(await screen.findByRole("button", { name: /cancel the restore/i }));

    expect(cancelRestore).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(screen.queryByRole("status", { name: /restore waiting/i })).not.toBeInTheDocument());
  });

  it("shows no notice when nothing is waiting", async () => {
    getPendingRestore.mockResolvedValue({ pending: null });

    renderPanel();

    await screen.findByText(BACKUP.name.replace("shortlist_", "").replace(".db", ""));
    expect(screen.queryByRole("status", { name: /restore waiting/i })).not.toBeInTheDocument();
  });

  it("asks again after a restore is confirmed, so the notice appears without a reload", async () => {
    getPendingRestore
      .mockResolvedValueOnce({ pending: null })
      .mockResolvedValue({ pending: { backup: BACKUP.name, requested_at: "2026-09-14T00:00:00+00:00" } });
    restoreBackup.mockResolvedValue({ restored: BACKUP.name, message: "Ready to restore.", privacy_note: "Rows note." });

    renderPanel();
    await userEvent.click(await screen.findByRole("button", { name: restoreButtonName }));
    await userEvent.click(screen.getByRole("button", { name: "Confirm" }));

    expect(await screen.findByRole("status", { name: /restore waiting/i })).toBeInTheDocument();
  });

  it("warns what a restore resets, then restores the backup whose button was pressed", async () => {
    const older = { ...BACKUP, name: "shortlist_20260901_030000_scheduled.db", created_at: "2026-09-01T03:00:00Z" };
    getBackups.mockResolvedValue([BACKUP, older]);
    getPendingRestore.mockResolvedValue({ pending: null });
    restoreBackup.mockResolvedValue({ restored: older.name, message: "Ready to restore.", privacy_note: "Rows note." });

    renderPanel();
    await userEvent.click(await screen.findByRole("button", { name: `Restore the backup from ${formatDate(older.created_at)}` }));
    expect(screen.getByRole("alert")).toHaveTextContent(/narrowed a shared row.s audience/i);
    expect(restoreBackup).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Confirm" }));

    await waitFor(() => expect(restoreBackup).toHaveBeenCalledTimes(1));
    // Read by position: TanStack Query hands the mutation function a second argument of its own.
    expect(restoreBackup.mock.calls[0]?.[0]).toBe(older.name);
  });

  it("says why a restore was refused, and what to do about it", async () => {
    getPendingRestore.mockResolvedValue({ pending: null });
    restoreBackup.mockRejectedValue(new ApiError(404, "backup not found"));

    renderPanel();
    await userEvent.click(await screen.findByRole("button", { name: restoreButtonName }));
    await userEvent.click(screen.getByRole("button", { name: "Confirm" }));

    expect(await screen.findByText("backup not found")).toBeInTheDocument();
    expect(screen.getByText(/Reload this page and pick another/)).toBeInTheDocument();
  });

  it("says nothing is ready after the waiting restore is cancelled", async () => {
    getPendingRestore
      .mockResolvedValueOnce({ pending: null })
      .mockResolvedValueOnce({ pending: { backup: BACKUP.name, requested_at: "2026-09-14T00:00:00+00:00" } })
      .mockResolvedValue({ pending: null });
    restoreBackup.mockResolvedValue({ restored: BACKUP.name, message: "Ready to restore.", privacy_note: "Rows note." });
    cancelRestore.mockResolvedValue({ pending: null });

    renderPanel();
    await userEvent.click(await screen.findByRole("button", { name: restoreButtonName }));
    await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
    await userEvent.click(await screen.findByRole("button", { name: /cancel the restore/i }));

    await waitFor(() => expect(screen.queryByRole("status", { name: /restore waiting/i })).not.toBeInTheDocument());
    expect(screen.queryByText(/Ready to restore/)).not.toBeInTheDocument();
    expect(screen.queryByText("Rows note.")).not.toBeInTheDocument();
  });
});

describe("BackupPanel — after the restart", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    getBackups.mockResolvedValue([BACKUP]);
    getSettings.mockResolvedValue({});
    getSchedule.mockResolvedValue({ jobs: [], rows: [] });
  });

  it("does not ask for another restart once the waiting restore has been applied", async () => {
    getPendingRestore
      .mockResolvedValueOnce({ pending: null })
      .mockResolvedValueOnce({ pending: { backup: BACKUP.name, requested_at: "2026-09-14T00:00:00+00:00" } })
      .mockResolvedValue({ pending: null });
    restoreBackup.mockResolvedValue({ restored: BACKUP.name, message: "Ready to restore.", privacy_note: "Rows note." });

    const client = renderPanel();
    await userEvent.click(await screen.findByRole("button", { name: restoreButtonName }));
    await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
    await screen.findByRole("status", { name: /restore waiting/i });

    // The container restarted with this tab still open: the next read says nothing is waiting.
    await client.invalidateQueries();

    await waitFor(() => expect(screen.queryByRole("status", { name: /restore waiting/i })).not.toBeInTheDocument());
    expect(screen.queryByText(/Ready to restore/)).not.toBeInTheDocument();
    expect(screen.queryByText("Rows note.")).not.toBeInTheDocument();
  });

  it("shows a skeleton while the backups are still loading", () => {
    getBackups.mockReturnValue(new Promise(() => {}));
    getPendingRestore.mockResolvedValue({ pending: null });

    renderPanel();

    expect(screen.getByRole("status", { name: "Loading backups" })).toBeInTheDocument();
  });
});

describe("BackupPanel — its schedule", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    getBackups.mockResolvedValue([BACKUP]);
    getPendingRestore.mockResolvedValue({ pending: null });
    getSettings.mockResolvedValue({});
  });

  it("labels the blank schedule chip with the built-in backup time", async () => {
    // The backup panel draws its own CronPicker, so the Built-in label that reached the generic job
    // panel missed it and it still read "Daily" (seen live on 2026-09-28).
    getSchedule.mockResolvedValue({
      jobs: [
        {
          type: "job",
          kind: "backup.take",
          label: "Back up the database",
          description: "",
          setting: "backup.cron",
          cron: "",
          using_default: true,
          default_cron: "0 3 * * *",
          optional: false,
          writes_plex: false,
          next_run: "2026-09-29T03:00:00Z",
        },
      ],
      rows: [],
    });
    renderPanel();

    expect(await screen.findByRole("button", { name: "Built-in (03:00)" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Daily" })).toBeNull();
  });

  it("names the server's own default time when there is no backup yet, not a copy kept here", async () => {
    getBackups.mockResolvedValue([]);
    getSchedule.mockResolvedValue({
      jobs: [{ type: "job", kind: "backup.take", cron: "", default_cron: "30 2 * * *" }],
      rows: [],
    });

    renderPanel();

    expect(await screen.findByText(/One is created automatically every day at 2:30 AM\./)).toBeInTheDocument();
  });
});
