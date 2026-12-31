import { type ReactNode, useEffect } from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router";

import { type Modified, settingContainer } from "@/components/settings/modified-marks";
import { TitleLine } from "@/components/settings/modified";
import {
  isSettingsTab,
  OLD_TABS,
  resolveSettingsAnchor,
  SETTINGS_TABS,
  type SettingsTab,
  settingsTabForHash,
} from "@/components/settings/sections";
import { Select } from "@/components/ui/select";
import { TabPanel, Tabs } from "@/components/ui/tabs";
import { scrollBehavior } from "@/lib/scroll-behavior";
import { selectedClass, unselectedClass } from "@/lib/selected";
import { useScrollSpy } from "@/lib/hooks/use-scroll-spy";
import { cn } from "@/lib/utils";

/** Below the sticky "Jump to" bar on a phone, or near the top of the window beside the jump list. */
function settingsReadingLine(): number {
  return window.matchMedia?.("(max-width: 767px)").matches ? 200 : 140;
}

/** The tab the address names, or — for `/settings` and old `/settings#…` links — the one it means. */
function useSettingsTab(): SettingsTab {
  const { tab } = useParams();
  const { hash } = useLocation();
  if (isSettingsTab(tab)) return tab;
  return (tab && !hash && OLD_TABS[tab]?.tab) || settingsTabForHash(hash);
}

/** A hand-typed `#%zz` must not take the page down; treat it as the literal text it is. */
function safeDecode(fragment: string): string {
  try {
    return decodeURIComponent(fragment);
  } catch {
    return fragment;
  }
}

/** Where an anchor lives: by name for the ones Settings knows, otherwise by finding the element in
 *  whichever tab panel holds it (a field deep inside a tab). */
function locate(id: string): { tab: SettingsTab; anchor: string } | null {
  const known = resolveSettingsAnchor(id);
  if (known) return known;
  const owner = document.getElementById(id)?.closest<HTMLElement>("[data-settings-tab]")?.dataset.settingsTab;
  return isSettingsTab(owner) ? { tab: owner, anchor: id } : null;
}

/**
 * The Settings tabs, all mounted, one shown.
 *
 * Every tab stays mounted so an unsaved connection edit or a half-typed row name survives a trip to
 * another tab — the same promise the single continuous page made. The address decides which one
 * shows: `/settings/<tab>`. `/settings` and every old `/settings#section` link are rewritten in
 * place to the tab that section lives on now, and an in-page `#anchor` that belongs to another tab
 * (a "Set it up in Connections" link, say) switches to that tab.
 */
export function SettingsTabs({ content }: { content: Partial<Record<SettingsTab, ReactNode>> }) {
  const tab = useSettingsTab();
  const { tab: named } = useParams();
  const { hash, key, search } = useLocation();
  const navigate = useNavigate();

  useEffect(() => {
    const id = safeDecode(hash.slice(1)) || (named && OLD_TABS[named]?.anchor);
    const target = id ? locate(id) : null;
    const wantTab = target?.tab ?? tab;
    const wantHash = target ? `#${target.anchor}` : hash;
    if (named !== wantTab || wantHash !== hash) {
      void navigate({ pathname: `/settings/${wantTab}`, search, hash: wantHash }, { replace: true });
      return;
    }
    if (!target) return;
    // The same anchor may be followed again after manual scrolling. Each navigation has a new
    // location key even when its hash is unchanged, so the jump repeats.
    document.getElementById(target.anchor)?.scrollIntoView({ behavior: scrollBehavior(), block: "start" });
  }, [hash, key, named, navigate, search, tab]);

  return (
    <>
      <Tabs<SettingsTab>
        id="settings"
        ariaLabel="Settings"
        value={tab}
        onChange={(next) => void navigate({ pathname: `/settings/${next}`, search })}
        options={SETTINGS_TABS}
        className="mb-6"
      />
      {SETTINGS_TABS.map(({ value }) => (
        <TabPanel
          key={value}
          id="settings"
          value={value}
          hidden={value !== tab}
          data-settings-tab={value}
          className="min-w-0"
        >
          {content[value]}
        </TabPanel>
      ))}
    </>
  );
}

/**
 * A tab's sections with a jump list beside them: a sticky column on a wide screen, a sticky "Jump to"
 * select on a phone (a row of chips ran off the edge and clipped its last label).
 */
export function SectionsWithJumps({
  tab,
  label,
  sections,
  children,
}: {
  tab: SettingsTab;
  label: string;
  sections: readonly { id: string; label: string }[];
  children: ReactNode;
}) {
  const { hash } = useLocation();
  const ids = sections.map((section) => section.id);
  const fromHash = hash.slice(1);
  // The section being read, even when the address still names a previously clicked anchor.
  const active = useScrollSpy(ids, settingsReadingLine, ids.includes(fromHash) ? fromHash : ids[0]);
  return (
    <WithMenu tab={tab} label={label} prefix="Jump to:" sections={sections} active={active}>
      <div className="min-w-0 space-y-10">{children}</div>
    </WithMenu>
  );
}

/**
 * A menu beside (or, on a phone, a select above) the content, each entry an anchor on a tab. `active` is the entry
 * marked as current; `note` is a short state shown at the right of a desktop entry.
 */
export function WithMenu({
  tab,
  label,
  prefix,
  sections,
  active,
  children,
}: {
  tab: SettingsTab;
  label: string;
  prefix: string;
  sections: readonly { id: string; label: string; note?: string }[];
  active: string;
  children: ReactNode;
}) {
  const { search } = useLocation();
  const navigate = useNavigate();
  return (
      <div className="md:grid md:grid-cols-[11rem_minmax(0,1fr)] md:gap-8">
        <div className="sticky top-14 z-10 -mx-4 mb-6 border-b bg-background px-4 py-2 md:top-6 md:mx-0 md:mb-0 md:self-start md:border-0 md:bg-transparent md:p-0">
          <label className="flex items-center gap-2 rounded-md border bg-card px-3 py-2 text-sm md:hidden">
            <span className="shrink-0 text-muted-foreground">{prefix}</span>
            <Select
              aria-label={label}
              value={active}
              onChange={(event) => void navigate({ pathname: `/settings/${tab}`, search, hash: `#${event.target.value}` })}
              // Bare inside its bordered label: the label is the box.
              className="h-auto w-auto min-w-0 flex-1 rounded-none border-0 bg-transparent p-0 font-medium shadow-none"
            >
              {sections.map((section) => (
                <option key={section.id} value={section.id}>
                  {section.label}
                </option>
              ))}
            </Select>
          </label>
          <nav aria-label={label} className="hidden md:flex md:flex-col md:gap-1.5">
            {sections.map((section) => {
              const current = active === section.id;
              return (
                <Link
                  key={section.id}
                  to={{ pathname: `/settings/${tab}`, search, hash: `#${section.id}` }}
                  aria-current={current ? "true" : undefined}
                  className={cn(
                    "flex justify-between gap-2 rounded-md border px-2.5 py-1.5 text-[13px] transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                    current ? cn(selectedClass, "font-medium shadow-selected-y") : cn(unselectedClass, "border-transparent bg-transparent"),
                  )}
                >
                  <span>{section.label}</span>
                  {section.note && <span className="text-xs text-muted-foreground">{section.note}</span>}
                </Link>
              );
            })}
          </nav>
        </div>
        <div className="min-w-0">{children}</div>
      </div>
  );
}

/** One section of a tab: its heading, one line under it, and its rows in a single panel. */
export function SettingsSection({
  id,
  title,
  description,
  children,
  className,
  modified,
  aside,
}: {
  id: string;
  title: ReactNode;
  /** A short state beside the heading, outside its name. */
  aside?: ReactNode;
  description?: ReactNode;
  children: ReactNode;
  className?: string;
  /** Set when the section's own setting differs from its default: offers the way back. */
  modified?: Modified;
}) {
  return (
    <section id={id} aria-labelledby={`${id}-title`} {...settingContainer(cn("scroll-mt-32 space-y-3 md:scroll-mt-8", className))}>
      <div className="space-y-1">
        <div className="flex items-center justify-between gap-4">
          <TitleLine modified={modified} name={typeof title === "string" ? title : "this setting"}>
            {/* Focusable so a control that removes itself can hand the keyboard to the section it opens. */}
            <h2 id={`${id}-title`} tabIndex={-1} className="rounded-sm text-lg font-semibold tracking-tight focus:outline-none focus-visible:ring-2 focus-visible:ring-ring">
              {title}
            </h2>
          </TitleLine>
          {aside}
        </div>
        {description && <p className="max-w-prose text-sm text-muted-foreground">{description}</p>}
      </div>
      {children}
    </section>
  );
}

/** The single panel a section's rows sit in. One card depth: nothing inside it is a card. */
export function SettingsPanel({ children, className }: { children: ReactNode; className?: string }) {
  return <div className={cn("divide-y overflow-hidden rounded-lg border bg-card", className)}>{children}</div>;
}

/** A setting whose control sits beside it: name and what it does on the left, the control on the right. */
export function SettingRow({
  title,
  description,
  control,
  children,
  id,
  modified,
}: {
  title: ReactNode;
  description?: ReactNode;
  control?: ReactNode;
  /** Further lines under the description: an effect, a link, an inline fix. */
  children?: ReactNode;
  id?: string;
  /** Set when the value differs from its default: offers the way back. */
  modified?: Modified;
}) {
  return (
    <div id={id} {...settingContainer("scroll-mt-32 px-4 py-4 sm:px-5 md:scroll-mt-8")}>
      <div className="flex items-start justify-between gap-5">
        <div className="min-w-0 space-y-1">
          <TitleLine modified={modified} name={typeof title === "string" ? title : "this setting"}>
            <p className="text-sm font-medium">
              {title}
            </p>
          </TitleLine>
          {description && <p className="max-w-prose text-sm text-muted-foreground">{description}</p>}
        </div>
        {control && <div className="shrink-0">{control}</div>}
      </div>
      {children && <div className="mt-2 space-y-2">{children}</div>}
    </div>
  );
}

/** A setting whose control is wide (presets, a slider, a chart): heading on top, control below. */
export function SettingBlock({
  title,
  htmlFor,
  description,
  modified,
  children,
}: {
  title: ReactNode;
  htmlFor?: string;
  /** Set when the value differs from its default: offers the way back. */
  modified?: Modified;
  description?: ReactNode;
  children: ReactNode;
}) {
  return (
    <div {...settingContainer("space-y-3 px-4 py-4 sm:px-5")}>
      <div className="space-y-1">
        <TitleLine modified={modified} name={typeof title === "string" ? title : "this setting"}>
          {htmlFor ? (
            <label htmlFor={htmlFor} className="block text-sm font-medium">
              {title}
            </label>
          ) : (
            <p className="text-sm font-medium">
              {title}
            </p>
          )}
        </TitleLine>
        {description && <p className="max-w-prose text-sm text-muted-foreground">{description}</p>}
      </div>
      {children}
    </div>
  );
}
