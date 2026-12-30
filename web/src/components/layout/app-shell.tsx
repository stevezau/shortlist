import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  BookOpen,
  CircleAlert,
  CircleCheck,
  CircleQuestionMark,
  Coffee,
  Gauge,
  Inbox,
  Library,
  ListChecks,
  Loader2,
  LogOut,
  MessageCircle,
  PanelLeftClose,
  PanelLeftOpen,
  Rows3,
  Settings as SettingsIcon,
  ShieldCheck,
  Star,
  Users as UsersIcon,
  type LucideIcon,
} from "lucide-react";
import { Suspense, useState, type CSSProperties } from "react";
import { NavLink, Outlet, useLocation, useNavigate } from "react-router";

import { AskPanel } from "@/components/ask/ask-panel";
import { HomeWordmark } from "@/components/brand";
import { ActivityPill } from "@/components/layout/activity-pill";
import { ActivityIndicator } from "@/components/layout/activity-indicator";
import { MobileNavigation } from "@/components/layout/mobile-navigation";
import { NotificationBell } from "@/components/layout/notification-bell";
import type { ShellContext } from "@/components/layout/shell-context";
import { WhatsNewDialog } from "@/components/layout/whats-new-dialog";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { api, apiErrorMessage } from "@/lib/api";
import { whenFollowed } from "@/lib/click-target";
import { buildLabel, settingBool } from "@/lib/format";
import { privacyNeedsAttention, usePrivacyGlance } from "@/lib/privacy/privacy-attention";
import {
  queryKeys,
  useAskAvailability,
  useCollections,
  useDismissNotification,
  useRequestsWaiting,
  useSession,
  useSettings,
  useUsers,
  useVersion,
} from "@/lib/queries";
import { clearCachedReports } from "@/lib/report-cache";
import { useAsk } from "@/lib/hooks/use-ask";
import { useAskNotice } from "@/lib/hooks/use-ask-notice";
import { useJobToasts } from "@/lib/hooks/use-job-toasts";
import { useRailCollapsed } from "@/lib/hooks/use-rail-collapsed";
import { selectedVerticalClass } from "@/lib/selected";
import { useSSE } from "@/lib/sse";
import { COFFEE_URL, DOCS_URL, STAR_ASK_ID, STAR_URL } from "@/lib/support";
import { toast, Toaster } from "sonner";

import { cn } from "@/lib/utils";

type NavKey = "dashboard" | "rows" | "users" | "privacy" | "library" | "runs" | "requests" | "activity" | "settings" | "issue";

const NAV_ITEMS: { key: NavKey; to: string; label: string; icon: LucideIcon; end: boolean }[] = [
  { key: "dashboard", to: "/", label: "Dashboard", icon: Gauge, end: true },
  { key: "rows", to: "/rows", label: "Rows", icon: Rows3, end: false },
  { key: "users", to: "/users", label: "Users", icon: UsersIcon, end: false },
  { key: "library", to: "/library", label: "Library", icon: Library, end: false },
  { key: "privacy", to: "/privacy", label: "Privacy", icon: ShieldCheck, end: false },
  { key: "runs", to: "/runs", label: "Runs", icon: ListChecks, end: false },
  { key: "requests", to: "/requests", label: "Requests", icon: Inbox, end: false },
  { key: "activity", to: "/activity", label: "Activity", icon: Activity, end: false },
  { key: "settings", to: "/settings", label: "Settings", icon: SettingsIcon, end: false },
  // "Report a bug" and "Copy diagnostics" live on this page: a bug report wants diagnostics attached, and it
  // puts both together with the checks that answer most reports before they are filed.
  { key: "issue", to: "/issue", label: "Have an issue?", icon: CircleQuestionMark, end: false },
];

/** One row of the rail. Shared by the main items and the bottom block, so both read as one list. */
const navLinkClass =
  "flex items-center gap-2.5 rounded-lg border border-transparent px-3 py-2 text-sm font-medium transition-colors";
const navLinkIdleClass = "text-muted-foreground hover:bg-elevated hover:text-foreground";
/** The footer's icon-only links: a square with a visible keyboard focus. */
const iconLinkClass =
  "flex h-9 w-9 items-center justify-center rounded-md border border-transparent transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring";

/**
 * What the rail says beside its items, from answers the app already has.
 *
 * The Rows and Users counts fetch on first render (each shares its page's cache entry), so the
 * numbers are there before anyone opens either page. `/api/users` is one grouped query per metric, so it is cheap
 * enough to load with the app. The privacy status and settings are fetched too (the
 * privacy one is held for five minutes — see `usePrivacyGlance`), because a warning that only appears after visiting the page it warns about is
 * no warning.
 */
function useNavBadges() {
  const rows = useCollections();
  const users = useUsers();
  const privacy = usePrivacyGlance();
  const settings = useSettings();
  const requestsWaiting = useRequestsWaiting();
  const queryClient = useQueryClient();
  // A run fills the inbox, the dashboard and the privacy reading, and it can finish while any page is open.
  useSSE({
    onRunFinished: () => {
      for (const queryKey of [queryKeys.requests, queryKeys.report, queryKeys.privacyStatus])
        void queryClient.invalidateQueries({ queryKey });
    },
  });
  const requestsOff = settings.data !== undefined && !settingBool(settings.data, "requests.enabled");
  return {
    rowsCount: rows.data?.length,
    usersCount: users.data?.length,
    privacyAttention: privacyNeedsAttention(privacy.data),
    // Only once the answer is in: a dimmed item that brightens a second later reads as a glitch.
    requestsOff,
    // Something to act on, unlike the totals beside Rows and Users, so none waiting shows nothing.
    requestsWaiting: requestsOff ? 0 : (requestsWaiting.data ?? 0),
  };
}

/** The docs site, in the rail's bottom block. */
export function HelpLinks() {
  return (
    <a
      href={DOCS_URL}
      target="_blank"
      rel="noopener noreferrer"
      aria-label="Help & docs"
      title="Help & docs"
      className={cn(iconLinkClass, navLinkIdleClass)}
    >
      <BookOpen className="h-4 w-4 shrink-0" aria-hidden="true" />
    </a>
  );
}

/** Signed-in owner, a sign-out button, and the build, at the foot of the rail. The folded rail shows none of
 *  it: a lone sign-out arrow there read as "Expand sidebar", and signing out is rare enough to expand first. */
function SessionFooter({ collapsed }: { collapsed: boolean }) {
  const session = useSession();
  const version = useVersion();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const logout = useMutation({
    mutationFn: api.logout,
    onSuccess: () => {
      clearCachedReports();
      queryClient.clear(); // drop every cached query so no stale owner data lingers
      navigate("/login");
    },
    onError: (error) => toast.error(apiErrorMessage(error, "Couldn’t sign out. Try again.")),
  });

  if (collapsed) {
    return <div className="pb-4" />;
  }

  return (
    <div className="space-y-1.5 px-3 pb-4 pt-2">
      {session.data?.username && (
        <p className="truncate px-1 text-xs text-muted-foreground">
          Signed in as{" "}
          <span className="font-medium text-foreground">
            {session.data.username}
          </span>
        </p>
      )}
      <Button
        variant="ghost"
        size="sm"
        className="w-full justify-start text-muted-foreground hover:text-foreground"
        onClick={() => logout.mutate()}
        loading={logout.isPending}
      >
        {!logout.isPending && <LogOut aria-hidden="true" />}
        Sign out
      </Button>
      {/* The full commit on hover — the short one fits the sidebar, a bug report wants all of it. */}
      <p
        className="px-1 text-xs break-all text-muted-foreground"
        title={version.data?.git_sha || undefined}
      >
        {buildLabel(version.data)}
      </p>
    </div>
  );
}

/** A star and a coffee, in the rail's bottom block beside Help, never behind an About menu (owner
 *  decision). Only the icons take colour. Not among the main nav items, and never a prompt that pops
 *  over the page or follows people around: people self-host to get away from being sold to. A
 *  one-time notification in the bell is the only ask. Exported for its test. */
export function SupportLinks() {
  // Quiet: GitHub still opened, and the bell only asks once more.
  const answerStarAsk = useDismissNotification({ quiet: true });
  return (
    <>
      <a
        href={STAR_URL}
        target="_blank"
        rel="noopener noreferrer"
        aria-label="Star on GitHub"
        title="Star on GitHub"
        {...whenFollowed(() => answerStarAsk.mutate(STAR_ASK_ID))}
        className={cn(iconLinkClass, navLinkIdleClass)}
      >
        <Star className="h-4 w-4 shrink-0 fill-primary text-primary" aria-hidden="true" />
      </a>
      <a
        href={COFFEE_URL}
        target="_blank"
        rel="noopener noreferrer"
        aria-label="Buy me a coffee"
        title="Buy me a coffee"
        className={cn(iconLinkClass, navLinkIdleClass)}
      >
        <Coffee className="h-4 w-4 shrink-0 text-support" aria-hidden="true" />
      </a>
    </>
  );
}

/** The nav body — links, the live activity pill, and the bottom block. Shared by the desktop rail
 *  and the mobile slide-out drawer, so both always show exactly the same navigation. Exported for
 *  the drawer's test. Only the desktop rail ever passes `collapsed`. */
export function NavBody({ collapsed = false, onAsk }: { collapsed?: boolean; onAsk?: () => void }) {
  const badges = useNavBadges();
  const counts: Partial<Record<NavKey, number | undefined>> = {
    rows: badges.rowsCount,
    users: badges.usersCount,
    requests: badges.requestsWaiting || undefined,
  };

  return (
    <>
      <nav
        aria-label="Main"
        className={cn("flex flex-1 flex-col gap-0.5 overflow-y-auto pb-3", collapsed ? "px-2" : "px-3")}
      >
        {NAV_ITEMS.map(({ key, to, label, icon: Icon, end }) => {
          const count = counts[key];
          const dimmed = key === "requests" && badges.requestsOff;
          const attention = key === "privacy" && badges.privacyAttention;
          // The dot and the dimming are visual, so the name carries them. A label rather than
          // sr-only text: accessible-name engines disagree on the space before a nested span.
          const waiting = key === "requests" && count !== undefined;
          const announced = attention
            ? `${label} (needs attention)`
            : dimmed
              ? `${label} (off)`
              : waiting
                ? `${label} (${count} awaiting approval)`
                : undefined;
          return (
            <div key={to}>
              <NavLink
                to={to}
                end={end}
                aria-label={collapsed ? (announced ?? label) : announced}
                title={
                  dimmed
                    ? "Requests are off. Turn them on in Settings → Requests → Basics."
                    : collapsed
                      ? label
                      : undefined
                }
                className={({ isActive }) =>
                  cn(
                    navLinkClass,
                    collapsed && "justify-center px-0",
                    isActive ? selectedVerticalClass : navLinkIdleClass,
                    // Faint, not hidden and not disabled: the page explains how to turn requests on.
                    dimmed && !isActive && "text-faint-foreground",
                  )
                }
              >
                {collapsed ? (
                  <span className="relative flex">
                    <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
                    {attention && (
                      <span aria-hidden="true" className="absolute -right-1 -top-1 size-2 rounded-full bg-warning" />
                    )}
                    {count !== undefined && (
                      <span
                        aria-hidden="true"
                        className={cn(
                          "absolute -right-2.5 -top-2.5 flex h-4 min-w-4 items-center justify-center rounded-full bg-elevated px-1 text-[10px] font-semibold",
                          waiting ? "text-warning" : "text-muted-foreground",
                        )}
                      >
                        {count}
                      </span>
                    )}
                  </span>
                ) : (
                  <>
                    <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
                    {label}
                    {attention && (
                      <span aria-hidden="true" className="ml-auto size-2 shrink-0 rounded-full bg-warning" />
                    )}
                    {count !== undefined && (
                      <span
                        aria-hidden="true"
                        className={cn(
                          "ml-auto text-xs",
                          waiting ? "font-semibold text-warning" : "font-normal text-muted-foreground",
                        )}
                      >
                        {count}
                      </span>
                    )}
                  </>
                )}
              </NavLink>
            </div>
          );
        })}
      </nav>
      {onAsk && (
        <div className={cn("pb-2", collapsed ? "flex justify-center px-2" : "px-3")}>
          <Button
            variant="outline"
            size={collapsed ? "icon" : "sm"}
            className={collapsed ? undefined : "w-full"}
            aria-label={collapsed ? "Ask Shortlist" : undefined}
            title={collapsed ? "Ask Shortlist" : undefined}
            onClick={onAsk}
          >
            <MessageCircle aria-hidden="true" />
            {!collapsed && "Ask Shortlist"}
          </Button>
        </div>
      )}
      <ActivityPill compact={collapsed} />
      <div className="mt-auto flex flex-wrap items-center justify-center gap-1 border-t px-3 pt-3">
        <HelpLinks />
        <SupportLinks />
      </div>
      <SessionFooter collapsed={collapsed} />
    </>
  );
}

export function AppShell() {
  useJobToasts();
  const [collapsed, setCollapsed] = useRailCollapsed();
  const ToggleIcon = collapsed ? PanelLeftOpen : PanelLeftClose;
  const toggleLabel = collapsed ? "Expand sidebar" : "Collapse sidebar";
  const askAvailability = useAskAvailability().data;
  // Held here so the conversation survives closing the panel and changing page.
  const ask = useAsk();
  const notice = useAskNotice(askAvailability?.provider);
  const [asking, setAsking] = useState(false);
  const openAsk = askAvailability ? () => setAsking(true) : undefined;
  const { pathname } = useLocation();
  const askAbout = (question: string) => {
    setAsking(true);
    if (!question) return;
    // It stays in the box while the notice is still to be read, or another answer is being written.
    ask.hold(question);
    if (notice.accepted) void ask.send(pathname, question);
  };
  return (
    // The sidebar's width, for fixed elements that must centre on the page beside it.
    <div
      className="flex min-h-screen flex-col md:flex-row"
      style={{ "--sidebar-width": collapsed ? "4rem" : "15rem" } as CSSProperties}
    >
      {/* One Toaster for the whole app. `useJobToasts` announces background work through it.

          Themed to the app's own tokens rather than left on sonner's defaults, which render a WHITE
          card on a dark-only app. `richColors` is deliberately off: it paints success/error in
          sonner's palette, which does not match ours. */}
      <Toaster
        // Clear of the button that ends a page, at the right, and above the bars that stick to the bottom.
        // Centred on the page, not on the window. Higher on a phone, where those bars wrap onto a second line.
        position="bottom-center"
        className="md:!left-[calc(50%+var(--sidebar-width)/2)]"
        offset={{ bottom: "5rem" }}
        mobileOffset={{ bottom: "8rem" }}
        closeButton
        theme="dark"
        gap={8}
        toastOptions={{
          classNames: {
            toast:
              "!bg-elevated !border-border !text-foreground !rounded-lg !shadow-xl !gap-3 !px-4 !py-3 !text-sm",
            title: "!text-sm !font-medium !leading-tight",
            description: "!text-xs !text-muted-foreground !leading-snug",
            icon: "!m-0 !self-start !mt-0.5",
            closeButton:
              "!bg-elevated !border-border !text-muted-foreground hover:!text-foreground",
          },
        }}
        icons={{
          // The app's own spinner, so a running toast matches every other "in flight" indicator
          // instead of introducing a second visual language for the same idea.
          loading: (
            <Loader2
              className="h-4 w-4 animate-spin text-primary"
              aria-hidden
            />
          ),
          success: <CircleCheck className="h-4 w-4 text-success" aria-hidden />,
          error: (
            <CircleAlert
              className="h-4 w-4 text-destructive-text"
              aria-hidden
            />
          ),
        }}
      />
      <WhatsNewDialog />
      {askAvailability && (
        <AskPanel ask={ask} notice={notice} {...askAvailability} open={asking} onClose={() => setAsking(false)} />
      )}
      {/* Mobile top bar: wordmark + hamburger. Hidden once the sidebar appears at md. */}
      {/* `h-14` is what every bar that sticks below this one offsets itself by (`top-14`). */}
      <header className="sticky top-0 z-30 flex h-14 items-center justify-between border-b bg-card px-4 md:hidden">
        <HomeWordmark />
        <div className="flex items-center gap-1">
          {openAsk && (
            <Button variant="ghost" size="icon" aria-label="Ask Shortlist" onClick={openAsk}>
              <MessageCircle aria-hidden="true" />
            </Button>
          )}
          <ActivityIndicator align="right" />
          <NotificationBell align="right" />
          <MobileNavigation><NavBody /></MobileNavigation>
        </div>
      </header>

      {/* Desktop sidebar. Hidden on mobile (the drawer replaces it). */}
      <aside
        className={cn(
          "sticky top-0 z-30 hidden h-screen shrink-0 flex-col border-r bg-card transition-[width] motion-reduce:transition-none md:flex",
          collapsed ? "w-16" : "w-60",
        )}
      >
        <div
          className={cn(
            "flex items-center",
            collapsed ? "flex-col gap-1 px-2 py-4" : "justify-between px-5 py-5",
          )}
        >
          {!collapsed && <HomeWordmark />}
          <ActivityIndicator align="left" />
          <NotificationBell align="left" />
          <Button
            variant="ghost"
            size="icon"
            aria-label={toggleLabel}
            title={toggleLabel}
            className="text-muted-foreground hover:text-foreground"
            onClick={() => setCollapsed(!collapsed)}
          >
            <ToggleIcon aria-hidden="true" />
          </Button>
        </div>
        <NavBody collapsed={collapsed} onAsk={openAsk} />
      </aside>

      {/* `min-w-0` is load-bearing: a flex child defaults to `min-width:auto`, so without it `main`
          can never shrink below its widest unbreakable child and the WHOLE PAGE gains a horizontal
          scrollbar. One `whitespace-nowrap` button ("Run all rows now") did exactly that. */}
      <main className="min-w-0 flex-1 px-4 py-6 md:px-8 md:py-8">
        {/* Fill the width next to the left nav — dense pages (Runs, Requests, Users) were wasting half
            the screen at max-w-6xl. A high cap keeps line lengths sane on an ultrawide without floating
            a narrow block in the middle. Individual pages that want to stay narrow cap their own content. */}
        <div className="mx-auto max-w-[1800px]">
          {/* Pages load on first visit (App.tsx), and this boundary keeps the rail on screen while one
              does — the app-level fallback would blank the whole shell. */}
          <Suspense fallback={<Skeleton className="h-96 w-full" />}>
            <Outlet context={{ askAbout } satisfies ShellContext} />
          </Suspense>
        </div>
      </main>
    </div>
  );
}
