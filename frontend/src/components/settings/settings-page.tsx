"use client";

import { CheckCircle2, CircleDashed } from "lucide-react";
import Link from "next/link";
import { Fragment, useEffect, useState } from "react";
import { toast } from "sonner";

import { ErrorState } from "@/components/common/empty-state";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { ApiError, errorMessage } from "@/lib/api/client";
import { useIsAdmin, useMe, type Mode, type Policy } from "@/lib/api/hooks";
import { plural, usd } from "@/lib/format";
import { useUi } from "@/lib/store/ui";
import { applyTheme, readThemePreference, type ThemePreference } from "@/lib/theme";
import { cn } from "@/lib/utils";

import { ProviderKeys } from "./provider-keys";
import { useAppSettings, useSaveSessionDefaults, type AppSettings } from "./use-app-settings";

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

/** Read-only label and value pairs, laid out like the rows above. */
function Facts({ items }: { items: [string, React.ReactNode][] }) {
  return (
    <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-6 gap-y-2 text-small">
      {items.map(([label, value]) => (
        <Fragment key={label}>
          <dt className="text-text-muted">{label}</dt>
          <dd className="min-w-0 break-words text-right font-medium tabular-nums">{value}</dd>
        </Fragment>
      ))}
    </dl>
  );
}

function Hint({ children }: { children: React.ReactNode }) {
  return <p className="text-small text-text-muted">{children}</p>;
}

function Env({ children }: { children: React.ReactNode }) {
  return <code className="font-mono">{children}</code>;
}

const linkClass = "font-medium text-brand-text underline underline-offset-2";

/** Docker's memory notation ("4g", "512m") in words; anything else is shown as it is. */
export function memoryLabel(value: string): string {
  const m = /^(\d+(?:\.\d+)?)\s*([kmg])b?$/i.exec(value.trim());
  if (!m) return value;
  return `${m[1]} ${{ k: "KB", m: "MB", g: "GB" }[m[2].toLowerCase() as "k" | "m" | "g"]}`;
}

/** Trying again helps after a network or server error, not after a 4xx (for example an API without these routes). */
function retryable(err: unknown): boolean {
  return !(err instanceof ApiError) || err.status === 0 || err.status >= 500;
}

/** The server part of the page loads once. A load error is shown once, at the top; the sections only say "not loaded". */
function ServerPart({
  app,
  children,
}: {
  app: ReturnType<typeof useAppSettings>;
  children: (data: AppSettings) => React.ReactNode;
}) {
  if (app.isPending) {
    return (
      <div className="space-y-2" aria-busy>
        {[0, 1, 2].map((i) => (
          <Skeleton key={i} className="h-5 w-full" />
        ))}
      </div>
    );
  }
  if (app.isError) return <Hint>Not loaded.</Hint>;
  return <>{children(app.data)}</>;
}

function AutoApprove({ app }: { app: ReturnType<typeof useAppSettings> }) {
  const save = useSaveSessionDefaults();
  const saved = app.data?.session_defaults.auto_approve_plans ?? false;
  const checked = save.isPending && save.variables ? save.variables.auto_approve_plans : saved;
  return (
    <div className="flex items-start justify-between gap-3">
      <div className="min-w-0">
        <Label htmlFor="set-auto-approve">Auto-approve plans</Label>
        <p id="set-auto-approve-help" className="mt-1 text-caption text-text-muted">
          New sessions start building as soon as their plan is ready, without waiting for you. Sessions you already have
          keep their own setting.
        </p>
      </div>
      <Switch
        id="set-auto-approve"
        aria-describedby="set-auto-approve-help"
        checked={checked}
        disabled={!app.data || save.isPending}
        onCheckedChange={(on) =>
          save.mutate(
            { auto_approve_plans: on },
            {
              onSuccess: () =>
                toast.success(on ? "New sessions will approve their plans automatically" : "New sessions will wait for you to approve plans"),
              onError: (err) => toast.error(errorMessage(err)),
            },
          )
        }
      />
    </div>
  );
}

function BudgetFacts({ b, admin }: { b: AppSettings["budgets"]; admin: boolean }) {
  const spent = Number(b.month_spent_usd);
  const limit = Number(b.month_usd);
  const share = limit > 0 ? Math.min(spent / limit, 1) : 1;
  const reached = spent >= limit;
  return (
    <>
      <div className="space-y-2">
        <div className="flex flex-wrap items-baseline justify-between gap-x-3 text-small">
          <span className="text-text-muted">Spent this month</span>
          <span className="font-medium tabular-nums">
            {usd(spent)} of {usd(limit)}
            {reached && <span className="ml-2 text-danger-text">Limit reached</span>}
          </span>
        </div>
        <div className="h-1.5 overflow-hidden rounded-full bg-surface-2" aria-hidden>
          <div
            className={cn("h-full rounded-full", reached ? "bg-danger" : share >= 0.8 ? "bg-warning" : "bg-brand")}
            style={{ width: `${share * 100}%` }}
          />
        </div>
      </div>
      <Facts
        items={[
          ["Per month", usd(b.month_usd)],
          ["Per session", usd(b.session_usd)],
          ["Per task", usd(b.task_usd)],
        ]}
      />
      <Hint>
        When a budget is used up, the agent stops before its next model call and says which one.{" "}
        {admin && (
          <>
            Set them in <Env>.env</Env> on the server (<Env>MONTHLY_BUDGET_USD</Env>, <Env>SESSION_BUDGET_USD</Env>,{" "}
            <Env>TASK_BUDGET_USD</Env>), then restart it.{" "}
          </>
        )}
        The{" "}
        <Link href="/usage" className={linkClass}>
          Usage
        </Link>{" "}
        page shows where the money went.
      </Hint>
    </>
  );
}

function SandboxFacts({ s, admin }: { s: AppSettings["sandbox"]; admin: boolean }) {
  return (
    <>
      <Facts
        items={[
          ["CPU", plural(s.cpus, "CPU")],
          ["Memory", memoryLabel(s.memory)],
          ["Network", s.network === "none" ? "Off" : "On"],
          ["Idle timeout", plural(s.idle_minutes, "minute")],
          ["Image", <span key="image" className="font-mono font-normal">{s.image}</span>],
        ]}
      />
      <Hint>
        Each session runs in its own container with these limits. A sandbox left idle this long is stopped and starts again
        on the next command. A project can turn the network off on its settings page.
        {admin && (
          <>
            {" "}
            Set in <Env>.env</Env> on the server (<Env>SANDBOX_CPUS</Env>, <Env>SANDBOX_MEMORY</Env>,{" "}
            <Env>SANDBOX_NETWORK</Env>, <Env>SANDBOX_IDLE_MINUTES</Env>), then restart it.
          </>
        )}
      </Hint>
    </>
  );
}

function AboutFacts({ a }: { a: AppSettings["about"] }) {
  return (
    <Facts
      items={[
        ["Version", a.version],
        ["Database schema", <span key="schema" className="font-mono font-normal">{a.schema_revision ?? "Unknown"}</span>],
        ["Python", a.python],
      ]}
    />
  );
}

/** Settings (plan 7.4, ADR 0044). Theme, mode and policy are kept in this browser; the auto-approve default is saved
 * on the server. Sandbox limits and budgets come from .env and are shown read-only. */
export function SettingsPage() {
  const me = useMe();
  const isAdmin = useIsAdmin();
  const app = useAppSettings();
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
        {app.isError && (
          <ErrorState
            message={`Some settings could not be loaded: ${errorMessage(app.error)}`}
            onRetry={retryable(app.error) ? () => app.refetch() : undefined}
          />
        )}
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
          {isAdmin && <AutoApprove app={app} />}
          <Hint>
            Theme, mode and policy are kept in this browser.
            {isAdmin && (
              <>
                {" "}
                Model routing is set on the{" "}
                <Link href="/models" className={linkClass}>
                  Models
                </Link>{" "}
                page.
              </>
            )}
          </Hint>
        </Section>

        {isAdmin && (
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
            <ProviderKeys />
            <p className="text-small text-text-muted">
              Keys can also go in <code className="font-mono">.env</code> on the server (then restart it). A key saved here wins over the
              same key in <code className="font-mono">.env</code>.
              {me.data?.llm_mode !== "live" && (
                <>
                  {" "}
                  Keys are used only when <code className="font-mono">LLM_MODE=live</code>.
                </>
              )}
            </p>
          </Section>
        )}

        <Section id="sandbox" title="Sandbox">
          <ServerPart app={app}>{(d) => <SandboxFacts s={d.sandbox} admin={isAdmin} />}</ServerPart>
        </Section>

        <Section id="budgets" title="Budgets">
          <ServerPart app={app}>{(d) => <BudgetFacts b={d.budgets} admin={isAdmin} />}</ServerPart>
        </Section>

        <Section id="about" title="About">
          <p className="text-small text-text-muted">
            Signed in as {me.data?.email ?? "..."} · sign-in mode {me.data?.auth_mode ?? "..."}.
          </p>
          <ServerPart app={app}>{(d) => <AboutFacts a={d.about} />}</ServerPart>
          <Hint>
            <a href="/api/v1/docs" target="_blank" rel="noreferrer" className={linkClass}>
              API reference
            </a>{" "}
            (opens in a new tab).
            {isAdmin && (
              <>
                {" "}
                In the project folder: <Env>README.md</Env> (setup and running), <Env>docs/adr/</Env> (design decisions) and{" "}
                <Env>docs/progress.md</Env> (what is done and what is open).
              </>
            )}
          </Hint>
        </Section>
      </div>
    </div>
  );
}
