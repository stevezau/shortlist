import { useId } from "react";

import { Segmented } from "@/components/fields/segmented";
import { NameOrder } from "@/components/name-order";
import { settingContainer, useModifiedMarks } from "@/components/settings/modified-marks";
import { TitleLine } from "@/components/settings/modified";
import { useSaveBarReport } from "@/components/settings/save-bar-context";
import { SettingsPanel, SettingsSection } from "@/components/settings/section-layout";
import { useSettingsForm } from "@/lib/autosave";
import { settingString } from "@/lib/format";
import { CHOICE_ORDERS, NAME_CHOICES, OWNER_ORDER, type NameChoice } from "@/lib/people/name-sources";
import type { Settings } from "@/lib/types";

const choiceLabel = (choice: NameChoice) => NAME_CHOICES.find((entry) => entry.value === choice)?.label ?? choice;

/** Which name people see on their rows and in their emails (`row.user_name`, `email.user_name`). */
export function NamesSection({ settings }: { settings: Settings }) {
  const { form, set, ...save } = useSettingsForm(
    {
      rows: settingString(settings, "row.user_name", "shortlist") as NameChoice,
      emails: settingString(settings, "email.user_name", "username") as NameChoice,
    },
    (next) => ({ "row.user_name": next.rows, "email.user_name": next.emails }),
  );
  const setRows = (rows: NameChoice) => set({ rows });
  const setEmails = (emails: NameChoice) => set({ emails });

  useSaveBarReport("names", save);

  const mark = useModifiedMarks();

  return (
    <SettingsSection id="names" title="What people are called" description="What you see in Shortlist, and what people see on rows, posters and emails. In each order, the first name that’s filled in is used.">
      <SettingsPanel>
        <div className="space-y-2 px-4 py-4 sm:px-5">
          <p className="text-sm font-medium">You see</p>
          <NameOrder order={OWNER_ORDER} />
        </div>
        <Choice
          name="Name on rows and posters"
          value={form.rows}
          modified={mark("row.user_name", form.rows, { label: choiceLabel, reset: setRows })}
          onChange={setRows}
          note="Changing this renames rows on Plex that have {user} in their name. Posters, descriptions and names with {top_seed} or {theme} change on the next run."
        />
        <Choice
          name="Name in emails"
          value={form.emails}
          modified={mark("email.user_name", form.emails, { label: choiceLabel, reset: setEmails })}
          onChange={setEmails}
        />
        <p className="px-4 py-4 text-sm text-muted-foreground sm:px-5">
          To choose one person’s name, type it under Name they see on their page.
        </p>
      </SettingsPanel>
    </SettingsSection>
  );
}

function Choice({
  name,
  value,
  modified,
  onChange,
  note,
}: {
  name: string;
  value: NameChoice;
  modified: ReturnType<ReturnType<typeof useModifiedMarks>>;
  onChange: (value: NameChoice) => void;
  note?: string;
}) {
  const id = useId();
  return (
    <div {...settingContainer("space-y-2 px-4 py-4 sm:px-5")}>
      <TitleLine modified={modified} name={name}>
        <span id={id} className="text-sm font-medium">
          {name}
        </span>
      </TitleLine>
      <Segmented ariaLabelledBy={id} value={value} options={NAME_CHOICES} onChange={onChange} />
      <NameOrder order={CHOICE_ORDERS[value]} />
      {value === "shortlist" && (
        <p className="text-sm text-warning">
          People can read your nicknames and Tautulli names here, including any notes you put in them.
        </p>
      )}
      {note && <p className="text-sm text-muted-foreground">{note}</p>}
    </div>
  );
}
