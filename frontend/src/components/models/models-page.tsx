"use client";

import {
  CheckCircle2,
  ChevronRight,
  CircleSlash,
  FlaskConical,
  HelpCircle,
  KeyRound,
  Loader2,
  RefreshCw,
  TriangleAlert,
} from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { ErrorState } from "@/components/common/empty-state";
import { ListSkeleton } from "@/components/common/skeletons";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { errorMessage } from "@/lib/api/client";
import { useIsAdmin, useModels, useRefreshModels, useSetEndpointEnabled, useTestModel, type ModelsList } from "@/lib/api/hooks";
import { contextTokens, usd } from "@/lib/format";
import { cn } from "@/lib/utils";

import { RoutingCard } from "./routing-card";

type Model = ModelsList["models"][number];
type Endpoint = Model["endpoints"][number];

export const STATUS: Record<string, { label: string; icon: typeof CheckCircle2; cls: string }> = {
  available: { label: "Available", icon: CheckCircle2, cls: "text-success-text" },
  trial_only: { label: "Trial only", icon: FlaskConical, cls: "text-info-text" },
  no_key: { label: "No key", icon: KeyRound, cls: "text-text-muted" },
  unhealthy: { label: "Unhealthy", icon: TriangleAlert, cls: "text-danger-text" },
  missing: { label: "Missing", icon: HelpCircle, cls: "text-warning-text" },
  disabled: { label: "Disabled", icon: CircleSlash, cls: "text-text-muted" },
};

const TIER_DOT: Record<string, string> = { frontier: "bg-tier-frontier", open: "bg-tier-open", small: "bg-tier-small" };

export function StatusText({ status, reason }: { status: string; reason?: string | null }) {
  const s = STATUS[status] ?? STATUS.no_key;
  const Icon = s.icon;
  return (
    <span className={cn("inline-flex items-center gap-1.5", s.cls)} title={reason ?? undefined} data-testid="model-status">
      <Icon className="size-3.5 shrink-0" aria-hidden />
      {s.label}
    </span>
  );
}

const price = (v: string) => `$${Number(v).toFixed(Number(v) < 1 && Number(v) > 0 ? 3 : 2)}`;

function EndpointActions({ m, ep, onTest }: { m: Model; ep: Endpoint; onTest: (m: Model, ep: Endpoint) => void }) {
  const toggle = useSetEndpointEnabled();
  if (!useIsAdmin()) return null;
  return (
    <div className="flex justify-end gap-1">
      <Button size="xs" variant="outline" onClick={() => onTest(m, ep)} disabled={ep.status === "no_key"}>
        Test connection
      </Button>
      <Button
        size="xs"
        variant="ghost"
        disabled={toggle.isPending}
        onClick={() =>
          toggle.mutate(
            { endpointId: ep.id, enabled: !ep.enabled },
            { onError: (err) => toast.error(errorMessage(err)), onSuccess: () => toast.success(`${ep.id} ${ep.enabled ? "disabled" : "enabled"}`) },
          )
        }
        aria-label={`${ep.enabled ? "Disable" : "Enable"} ${ep.id}`}
      >
        {ep.enabled ? "Disable" : "Enable"}
      </Button>
    </div>
  );
}

function ModelRow({ m, onTest }: { m: Model; onTest: (m: Model, ep: Endpoint) => void }) {
  const [open, setOpen] = useState(false);
  const ep = m.endpoints.find((e) => e.id === m.endpoint_in_use) ?? m.endpoints[0];
  const many = m.endpoints.length > 1;
  return (
    <>
      <tr className="border-t align-top" data-testid="model-row" data-model={m.key}>
        <td className="py-2.5 pr-3">
          <div className="flex items-start gap-1">
            {many ? (
              <button
                type="button"
                onClick={() => setOpen((o) => !o)}
                aria-expanded={open}
                aria-label={`Endpoints of ${m.display_name}`}
                // The icon stays 14 px; the pseudo-element makes the hit area 26 px, and 40 px on phones (plan 7.9).
                className="relative mt-0.5 rounded-sm text-text-muted after:absolute after:-inset-1.5 hover:text-text max-[899px]:after:-inset-[13px]"
              >
                <ChevronRight className={cn("size-3.5 transition-transform", open && "rotate-90")} aria-hidden />
              </button>
            ) : (
              <span className="w-3.5 shrink-0" />
            )}
            <div className="min-w-0">
              <p className="font-medium">{m.display_name}</p>
              <p className="text-caption text-text-muted">{m.roles.length ? m.roles.map((r) => r.replace(/_/g, " ")).join(", ") : "not bound to a role"}</p>
            </div>
          </div>
        </td>
        <td className="py-2.5 pr-3">
          <span className="inline-flex items-center gap-1.5 rounded-full bg-surface-2 px-2 text-caption">
            <span className={cn("size-2 rounded-full", TIER_DOT[m.tier])} aria-hidden />
            {m.tier}
          </span>
        </td>
        <td className="py-2.5 pr-3 font-mono text-caption">{m.endpoint_in_use ?? <span className="text-text-muted">none</span>}</td>
        <td className="py-2.5 pr-3">
          <StatusText status={m.status} reason={ep.status_reason} />
          {ep.status_reason && m.status !== "available" && <p className="max-w-56 text-caption text-text-muted">{ep.status_reason}</p>}
        </td>
        <td className="py-2.5 pr-3 text-right tabular-nums">{contextTokens(m.context)}</td>
        <td className="py-2.5 pr-3 text-right tabular-nums" title="USD per 1M tokens: input / output">
          {price(ep.price.input)} / {price(ep.price.output)}
        </td>
        <td className="py-2.5 pr-3 text-right tabular-nums">{ep.p50_latency_ms != null ? `${(ep.p50_latency_ms / 1000).toFixed(1)} s` : "-"}</td>
        <td className="py-2.5 pr-3 text-right tabular-nums">{ep.error_rate_5m != null ? `${Math.round(ep.error_rate_5m * 100)} %` : "-"}</td>
        <td className="py-2.5">
          <EndpointActions m={m} ep={ep} onTest={onTest} />
        </td>
      </tr>
      {open &&
        m.endpoints.map((e) => (
          <tr key={e.id} className="bg-surface-2/50 text-small">
            <td className="py-1.5 pr-3 pl-8 font-mono text-caption" colSpan={3}>
              {e.id} <span className="text-text-muted">({e.provider}{e.terms === "trial" ? ", trial" : ""})</span>
            </td>
            <td className="py-1.5 pr-3">
              <StatusText status={e.status} reason={e.status_reason} />
            </td>
            <td />
            <td className="py-1.5 pr-3 text-right tabular-nums">
              {price(e.price.input)} / {price(e.price.output)}
            </td>
            <td className="py-1.5 pr-3 text-right tabular-nums">{e.p50_latency_ms != null ? `${(e.p50_latency_ms / 1000).toFixed(1)} s` : "-"}</td>
            <td className="py-1.5 pr-3 text-right tabular-nums">{e.error_rate_5m != null ? `${Math.round(e.error_rate_5m * 100)} %` : "-"}</td>
            <td className="py-1.5">
              <EndpointActions m={m} ep={e} onTest={onTest} />
            </td>
          </tr>
        ))}
    </>
  );
}

/** Models `/models` (plan 7.4): registry with status, connection test, enable/disable; routing settings. */
export function ModelsPage() {
  const models = useModels();
  const isAdmin = useIsAdmin();
  const refresh = useRefreshModels();
  const test = useTestModel();
  const [confirm, setConfirm] = useState<{ m: Model; ep: Endpoint } | null>(null);

  const runTest = () => {
    if (!confirm) return;
    const { m, ep } = confirm;
    setConfirm(null);
    test.mutate(ep.id, {
      onSuccess: (r) =>
        r.ok
          ? toast.success(`${m.display_name} answered in ${((r.latency_ms ?? 0) / 1000).toFixed(1)} s (cost ${usd(r.cost_usd, 6)})`)
          : toast.error(`${m.display_name}: ${r.error ?? "the test failed"}`),
      onError: (err) => toast.error(errorMessage(err)),
    });
  };

  const d = models.data;
  return (
    <div className="flex-1 overflow-y-auto">
      <div className="mx-auto w-full max-w-[1200px] space-y-6 px-4 py-6 min-[900px]:px-6">
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="text-title font-semibold">Models</h1>
          {d && (
            <span className="rounded-full bg-surface-2 px-2.5 py-0.5 text-caption text-text-muted">
              {d.llm_mode === "fake" ? "Demo mode: scripted models" : `Live · profile ${d.profile.replace(/_/g, " ")}`}
            </span>
          )}
          {isAdmin && (
            <Button
              size="sm"
              variant="outline"
              className="ml-auto"
              disabled={refresh.isPending}
              onClick={() =>
                refresh.mutate(undefined, {
                  onSuccess: (r) => {
                    const missing = Object.values(r.checked).filter((v) => v === "missing").length;
                    const errs = Object.keys(r.errors);
                    if (errs.length) toast.error(`Could not reach ${errs.join(", ")}`);
                    else toast.success(`Checked ${Object.keys(r.checked).length} endpoints${missing ? `, ${missing} missing` : ""}`);
                  },
                  onError: (err) => toast.error(errorMessage(err)),
                })
              }
            >
              {refresh.isPending ? <Loader2 className="size-4 animate-spin" aria-hidden /> : <RefreshCw className="size-4" aria-hidden />}
              Check model lists
            </Button>
          )}
        </div>
        <p className="text-small text-text-muted">
          {isAdmin ? (
            <>
              Status is checked without calling a model: the keys saved on the Settings page or in{" "}
              <code className="font-mono">.env</code>, recent errors, and each provider&apos;s model list. Only{" "}
              <strong className="font-medium">Test connection</strong> sends a request, after you confirm its cost.
            </>
          ) : (
            "The models this site can use, what they cost and which work they do. The agent picks one for each piece of work."
          )}
          {d?.verified_at && ` Prices and IDs verified ${d.verified_at}.`}
        </p>

        {models.isPending ? (
          <ListSkeleton rows={6} />
        ) : models.isError ? (
          <ErrorState message={errorMessage(models.error)} onRetry={() => models.refetch()} />
        ) : d ? (
          <section aria-labelledby="models-heading" className="rounded-xl border bg-surface">
            <h2 id="models-heading" className="sr-only">
              Model registry
            </h2>
            <div className="relative overflow-x-auto px-4">
              <table className="w-full min-w-[980px] text-small" data-testid="models-table">
                <thead className="text-left text-text-muted">
                  <tr>
                    <th className="py-2 pr-3 font-medium">Model</th>
                    <th className="py-2 pr-3 font-medium">Tier</th>
                    <th className="py-2 pr-3 font-medium">Endpoint in use</th>
                    <th className="py-2 pr-3 font-medium">Status</th>
                    <th className="py-2 pr-3 text-right font-medium">Context</th>
                    <th className="py-2 pr-3 text-right font-medium">Price in / out</th>
                    <th className="py-2 pr-3 text-right font-medium">p50 latency</th>
                    <th className="py-2 pr-3 text-right font-medium">Errors (5 min)</th>
                    <th className="py-2 text-right font-medium">
                      <span className="sr-only">Actions</span>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {d.models.map((m) => (
                    <ModelRow key={m.key} m={m} onTest={(mm, ep) => setConfirm({ m: mm, ep })} />
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        ) : null}

        {isAdmin && <RoutingCard demo={d?.llm_mode === "fake"} />}
      </div>

      <AlertDialog open={confirm !== null} onOpenChange={(o) => !o && setConfirm(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Test {confirm?.m.display_name}?</AlertDialogTitle>
            <AlertDialogDescription>
              This sends one short request to <span className="font-mono">{confirm?.ep.id}</span> (about 20 tokens in, 10 out).
              It costs about {usd(confirm?.ep.test_cost_usd ?? 0, 6)}
              {confirm?.ep.terms === "trial" ? " at list price; the free trial charges nothing" : ""}.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction onClick={runTest}>Send test request</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
