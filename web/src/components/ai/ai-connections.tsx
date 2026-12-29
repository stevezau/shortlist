import { KeyRound, Server, Waypoints } from "lucide-react";

import { ConnectionCard, type ConnectionField } from "@/components/connection-card";
import { settingString } from "@/lib/format";
import { AI_CHOICES, aiKind, CURATOR_PROVIDERS, findProvider } from "@/lib/providers";
import type { Settings } from "@/lib/types";

import { OpenRouterSignIn } from "./openrouter-sign-in";

/** Everything one of these connections saves. Remove resets all of it, whichever card it is on. */
const AI_KEYS = [
  "curator.provider",
  "curator.model",
  "curator.agent_model",
  "curator.api_key",
  "curator.openai_base_url",
];

const KEY_PROVIDERS = CURATOR_PROVIDERS.filter((p) => p.needsKey);

const MODEL: ConnectionField = {
  key: "curator.model",
  label: "Model (blank = a sensible default)",
  kind: "model",
  placeholder: "e.g. claude-haiku-4-5",
};

function agentModel(blankNote: string): ConnectionField {
  return { key: "curator.agent_model", label: "Model for AI rows", kind: "model", blankNote };
}

/**
 * The three connections of which one is in use at a time: OpenRouter, an API key, the owner's own server.
 * `#connection-llm` is where other pages send someone to connect or change it.
 */
export function AiConnections({ settings }: { settings: Settings }) {
  const inUse = aiKind(settings);
  const provider = settingString(settings, "curator.provider");
  const url = settingString(settings, "curator.openai_base_url");
  const inUseName = inUse === "none" ? "" : inUse === "key" ? (findProvider(provider)?.label ?? "") : AI_CHOICES[inUse].title;
  const replaces = (kind: string) => (inUse === "none" || inUse === kind ? undefined : `This replaces ${inUseName}.`);

  return (
    <div id="connection-llm" data-testid="connection-llm" className="scroll-mt-32 divide-y md:scroll-mt-8">
      {inUse === "openrouter" ? (
        <ConnectionCard
          service="llm"
          testId="connection-openrouter"
          title={AI_CHOICES.openrouter.title}
          purpose={AI_CHOICES.openrouter.settings}
          settings={settings}
          summary={settingString(settings, "curator.model")}
          isSetUp
          glyph={<Waypoints aria-hidden className="text-primary" />}
          base={{ "curator.provider": "openai_compatible", "curator.openai_base_url": url }}
          removeKeys={AI_KEYS}
          fields={[MODEL, agentModel("Blank uses the model above.")]}
          editExtra={(changed) => (
            <OpenRouterSignIn begin="Sign in again" beside="Key not working?" onFinished={changed} />
          )}
        />
      ) : (
        <section
          id="connection-openrouter"
          data-testid="connection-openrouter"
          aria-labelledby="connection-openrouter-title"
          className="space-y-2 px-4 py-4 sm:px-5"
        >
          <div className="flex items-center gap-3">
            <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg border bg-elevated">
              <Waypoints aria-hidden className="h-4 w-4 text-primary" />
            </span>
            <h3 id="connection-openrouter-title" className="flex flex-wrap gap-x-2 text-sm font-semibold leading-6">
              {AI_CHOICES.openrouter.title}
              <span className="font-normal text-muted-foreground">Not connected</span>
            </h3>
          </div>
          <div className="space-y-3 sm:pl-11">
            <p className="max-w-prose text-sm text-muted-foreground">{AI_CHOICES.openrouter.settings}</p>
            <OpenRouterSignIn beside={replaces("openrouter")} />
          </div>
        </section>
      )}
      <ConnectionCard
        // Remounted when it takes over or is replaced, so no test result or half-typed form crosses.
        key={inUse === "key" ? "key-in-use" : "key"}
        service="llm"
        testId="connection-ai-key"
        title={AI_CHOICES.key.title}
        purpose={AI_CHOICES.key.settings}
        settings={settings}
        summary={inUse === "key" ? (findProvider(provider)?.label ?? "") : ""}
        idleLabel="Not added"
        setUpLabel="Add a key"
        fresh={inUse !== "key"}
        base={{ "curator.provider": "anthropic", "curator.model": "", "curator.agent_model": "" }}
        replaces={replaces("key")}
        removeKeys={AI_KEYS}
        glyph={<KeyRound aria-hidden className="text-primary" />}
        fields={[
          {
            key: "curator.provider",
            label: "AI provider",
            kind: "select",
            options: KEY_PROVIDERS.map(({ id, label }) => ({ value: id, label })),
            // Switching provider invalidates the old provider's models and key.
            resets: ["curator.model", "curator.agent_model", "curator.api_key"],
          },
          MODEL,
          agentModel("Blank uses the model above. With Claude and no model above, it uses Claude Haiku 5.5."),
          {
            key: "curator.api_key",
            label: "API key",
            kind: "password",
            required: true,
            helpUrl: (v) => findProvider(v["curator.provider"] ?? "")?.keyUrl,
          },
        ]}
      />
      <ConnectionCard
        key={inUse === "server" ? "server-in-use" : "server"}
        service="llm"
        testId="connection-ai-server"
        title={AI_CHOICES.server.title}
        purpose={AI_CHOICES.server.settings}
        settings={settings}
        summary={inUse === "server" ? url : ""}
        isSetUp={inUse === "server"}
        idleLabel="Not added"
        setUpLabel="Add a server"
        fresh={inUse !== "server"}
        base={{ "curator.provider": "openai_compatible", "curator.model": "", "curator.agent_model": "" }}
        replaces={replaces("server")}
        removeKeys={AI_KEYS}
        glyph={<Server aria-hidden className="text-primary" />}
        fields={[
          {
            // `/v1` is appended server-side when the URL is a bare host.
            key: "curator.openai_base_url",
            label: "Server URL",
            kind: "text",
            placeholder: "http://localhost:11434",
            required: true,
          },
          { key: "curator.api_key", label: "API key (optional)", kind: "password" },
          MODEL,
          agentModel("Blank uses the model above."),
        ]}
      />
    </div>
  );
}
