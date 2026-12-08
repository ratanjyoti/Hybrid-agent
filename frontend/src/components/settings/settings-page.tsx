"use client";

import { CheckCircle2, CircleDashed } from "lucide-react";
import { useEffect, useState } from "react";

import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useMe, type Mode, type Policy } from "@/lib/api/hooks";
import { useUi } from "@/lib/store/ui";
import { applyTheme, readThemePreference, type ThemePreference } from "@/lib/theme";

function Section({ id, title, children }: { id: string; title: string; children: React.ReactNode }) {
  return (
    <section id={id} aria-labelledby={`${id}-h`} className="space-y-4 rounded-xl border bg-surface p-5">
      <h2 id={`${id}-h`} className="text-section font-semibold">
        {title}
      </h2>
      {children}
    </section>
  );
}

function Row({ id, label, children }: { id: string; label: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-3">
      <Label htmlFor={id}>{label}</Label>
      {children}
    </div>
  );
}

/** Settings (plan 7.4). Budgets and sandbox limits are read from .env; their editors arrive with M8. */
export function SettingsPage() {
  const me = useMe();
  const { mode, policy, setMode, setPolicy } = useUi();
  const [theme, setTheme] = useState<ThemePreference>("system");
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- read the stored preference once after mount
    setTheme(readThemePreference());
  }, []);

  return (
    <div className="flex-1 overflow-y-auto">
      <div className="mx-auto w-full max-w-[760px] space-y-6 px-4 py-6 min-[900px]:px-6">
        <h1 className="text-title font-semibold">Settings</h1>
        <Section id="general" title="General">
          <Row id="set-theme" label="Theme">
            <Select
              value={theme}
              onValueChange={(v) => {
                applyTheme(v as ThemePreference);
                setTheme(v as ThemePreference);
              }}
            >
              <SelectTrigger id="set-theme" className="w-40">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="system">System</SelectItem>
                <SelectItem value="light">Light</SelectItem>
                <SelectItem value="dark">Dark</SelectItem>
              </SelectContent>
            </Select>
          </Row>
          <Row id="set-mode" label="Default mode">
            <Select value={mode} onValueChange={(v) => setMode(v as Mode)}>
              <SelectTrigger id="set-mode" className="w-40">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="ask">Ask</SelectItem>
                <SelectItem value="plan">Plan</SelectItem>
                <SelectItem value="build">Build</SelectItem>
              </SelectContent>
            </Select>
          </Row>
          <Row id="set-policy" label="Default model policy">
            <Select value={policy} onValueChange={(v) => setPolicy(v as Policy)}>
              <SelectTrigger id="set-policy" className="w-40">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="auto">Auto</SelectItem>
                <SelectItem value="frontier_only">Frontier only</SelectItem>
                <SelectItem value="open_only">Open only</SelectItem>
              </SelectContent>
            </Select>
          </Row>
        </Section>

        <Section id="providers" title="Providers">
          <p className="flex items-center gap-2 text-body">
            {me.data?.has_provider_key ? (
              <>
                <CheckCircle2 className="size-4 text-success-text" aria-hidden /> At least one model key is configured.
              </>
            ) : (
              <>
                <CircleDashed className="size-4 text-text-muted" aria-hidden /> No model key is set.
              </>
            )}
          </p>
          <p className="text-small text-text-muted">
            Model mode: <strong className="font-medium text-text">{me.data?.llm_mode === "live" ? "Live" : "Demo (scripted, free)"}</strong>
          </p>
          <ol className="list-decimal space-y-1 pl-5 text-small text-text-muted">
            <li>
              Open <code className="font-mono">.env</code> in the project folder (copy <code className="font-mono">.env.example</code> if it
              does not exist).
            </li>
            <li>
              Add a key, for example <code className="font-mono">ANTHROPIC_API_KEY=...</code> or{" "}
              <code className="font-mono">DEEPINFRA_API_KEY=...</code>, and set <code className="font-mono">LLM_MODE=live</code>.
            </li>
            <li>
              Restart: <code className="font-mono">docker compose up -d</code>. Keys never leave the server.
            </li>
          </ol>
        </Section>

        <Section id="about" title="About">
          <p className="text-small text-text-muted">
            Signed in as {me.data?.email ?? "..."} · sign-in mode {me.data?.auth_mode ?? "..."}. Budgets, sandbox limits and routing are
            set in <code className="font-mono">.env</code> and <code className="font-mono">backend/config/models.yaml</code>.
          </p>
        </Section>
      </div>
    </div>
  );
}
