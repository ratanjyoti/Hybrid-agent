"use client";

import { ArrowDown, ArrowUp, GripVertical, Plus, X } from "lucide-react";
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
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Segmented, SegmentedItem } from "@/components/ui/segmented";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { errorMessage } from "@/lib/api/client";
import { useResetRouting, useRouting, useSaveRouting, type Routing, type RoutingSave } from "@/lib/api/hooks";
import { cn } from "@/lib/utils";

// Disabled endpoints are not part of the draft: the Models table changes them, and Save sends the current list.
type Draft = Pick<Routing, "profile" | "bindings" | "defaults" | "confidential_mode" | "allow_trial_endpoints">;
type Defaults = Routing["defaults"];

const PROFILE_TEXT: Record<string, string> = {
  hybrid: "Hybrid",
  frontier_only: "Frontier only",
  open_only: "Open only",
};
const PROFILE_HELP: Record<string, string> = {
  hybrid: "Open models do most of the coding; frontier models plan, review and take over when checks keep failing.",
  frontier_only: "Every coding task uses a frontier model. Highest quality, highest cost.",
  open_only: "Open models for every role, planning and review included. Lowest cost.",
};
const ROLE_TEXT: Record<string, string> = {
  intake: "Intake (classifies each message)",
  intake_analyst: "Intake code analysis (reads the matching code before routing)",
  planner: "Planner",
  planner_deep: "Deep planner (new projects and hard work)",
  reviewer: "Reviewer",
  reviewer_lite: "Light reviewer (sampled and large-diff reviews)",
  advisor: "Advisor (writes a fix plan, no tools)",
  frontier_executor: "Frontier executor (hard and risky tasks)",
  devops_executor: "DevOps executor",
  open_executor: "Open executor (most coding)",
  cheap_executor: "Cheap executor (small tasks the open models cannot do or reach)",
  small: "Small (docs, titles, summaries)",
  ask: "Ask and chat",
  rescue: "Rescue (last resort, you approve it)",
  judge: "Escalation judge (decides when the checks are unclear)",
  checker: "Logic check (tries to break a change that passed)",
  checker_deep: "Deep logic check (risky tasks)",
};

const NUMBER_FIELDS: { key: keyof Defaults; label: string; step: number; min: number; max?: number; help: string }[] = [
  { key: "review_sample_rate", label: "Review sample rate", step: 0.05, min: 0, max: 1, help: "Share of ordinary tasks a frontier model reviews (0 to 1)." },
  { key: "review_diff_lines_over", label: "Review diffs over (lines)", step: 50, min: 1, help: "Always review a diff larger than this." },
  { key: "compaction_at", label: "Compact context at", step: 0.05, min: 0.05, max: 0.95, help: "Share of the model's usable context before older turns are summarised." },
  { key: "escalate_context_at", label: "Escalate context at", step: 0.05, min: 0.05, max: 0.95, help: "After one compaction, escalate when the context passes this share." },
  { key: "loop_repeat_threshold", label: "Loop repeat threshold", step: 1, min: 2, help: "Identical tool calls in a row that count as a loop." },
  { key: "no_progress_steps", label: "No-progress steps", step: 1, min: 1, help: "Steps without a file change or passing check before the agent is considered stuck." },
];
const BUDGETS = [
  ["open_budget", "Open model run"],
  ["frontier_budget", "Frontier model run"],
  ["small_budget", "Small model run"],
] as const;

function draftOf(r: Routing): Draft {
  return {
    profile: r.profile,
    bindings: structuredClone(r.bindings),
    defaults: structuredClone(r.defaults),
    confidential_mode: r.confidential_mode,
    allow_trial_endpoints: r.allow_trial_endpoints,
  };
}

function BindingList({
  role,
  models,
  all,
  onChange,
}: {
  role: string;
  models: string[];
  all: Routing["models"];
  onChange: (next: string[]) => void;
}) {
  const [drag, setDrag] = useState<number | null>(null);
  const name = (k: string) => all.find((m) => m.key === k)?.display_name ?? k;
  const move = (from: number, to: number) => {
    if (to < 0 || to >= models.length || from === to) return;
    const next = models.slice();
    const [m] = next.splice(from, 1);
    next.splice(to, 0, m);
    onChange(next);
  };
  const free = all.filter((m) => !models.includes(m.key));
  return (
    <div className="space-y-1.5 rounded-lg border bg-background p-3" data-testid="binding" data-role={role}>
      <p className="text-small font-medium">{ROLE_TEXT[role] ?? role}</p>
      <ol className="space-y-1" aria-label={`${ROLE_TEXT[role] ?? role}: models in order of preference`}>
        {models.map((k, i) => (
          <li
            key={k}
            draggable
            onDragStart={() => setDrag(i)}
            onDragOver={(e) => e.preventDefault()}
            onDrop={() => {
              if (drag !== null) move(drag, i);
              setDrag(null);
            }}
            onDragEnd={() => setDrag(null)}
            className={cn("flex items-center gap-1 rounded-md border bg-surface px-1.5 py-1 text-small", drag === i && "opacity-50")}
          >
            <GripVertical className="size-3.5 shrink-0 cursor-grab text-text-muted" aria-hidden />
            <span className="w-4 shrink-0 text-caption text-text-muted tabular-nums">{i + 1}</span>
            <span className="min-w-0 flex-1 truncate" title={name(k)}>
              {name(k)}
            </span>
            <Button size="icon-xs" variant="ghost" aria-label={`Move ${name(k)} up`} disabled={i === 0} onClick={() => move(i, i - 1)}>
              <ArrowUp className="size-3.5" />
            </Button>
            <Button size="icon-xs" variant="ghost" aria-label={`Move ${name(k)} down`} disabled={i === models.length - 1} onClick={() => move(i, i + 1)}>
              <ArrowDown className="size-3.5" />
            </Button>
            <Button size="icon-xs" variant="ghost" aria-label={`Remove ${name(k)}`} disabled={models.length === 1} onClick={() => onChange(models.filter((x) => x !== k))}>
              <X className="size-3.5" />
            </Button>
          </li>
        ))}
      </ol>
      {free.length > 0 && (
        <Select value="" onValueChange={(v) => onChange([...models, v])}>
          <SelectTrigger className="h-7 w-full text-small" aria-label={`Add a model to ${ROLE_TEXT[role] ?? role}`}>
            <Plus className="size-3.5" aria-hidden />
            <SelectValue placeholder="Add a model" />
          </SelectTrigger>
          <SelectContent>
            {free.map((m) => (
              <SelectItem key={m.key} value={m.key}>
                {m.display_name} <span className="text-text-muted">· {m.tier}</span>
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      )}
    </div>
  );
}

/** Routing card (plan 7.4): profile, role bindings, thresholds, toggles; Save (validated) and Reset to file defaults. */
export function RoutingCard({ demo }: { demo?: boolean }) {
  const routing = useRouting();
  const save = useSaveRouting();
  const reset = useResetRouting();
  const [draft, setDraft] = useState<Draft | null>(null);
  // The profile whose role lists are shown. Separate from the default profile, so looking at (or editing) another
  // profile's lists does not change which profile Auto sessions use.
  const [view, setView] = useState<string | null>(null);
  const [confirmReset, setConfirmReset] = useState(false);

  if (routing.isPending) return <ListSkeleton rows={3} />;
  if (routing.isError) return <ErrorState message={errorMessage(routing.error)} onRetry={() => routing.refetch()} />;
  const r = routing.data;
  const d = draft ?? draftOf(r); // edits start from the saved settings
  const dirty = JSON.stringify(d) !== JSON.stringify(draftOf(r));
  const setDefaults = (patch: Partial<Defaults>) => setDraft({ ...d, defaults: { ...d.defaults, ...patch } });
  const shown = view ?? d.profile;

  const onSave = () =>
    save.mutate({ ...d, profile: d.profile as RoutingSave["profile"], disabled_endpoints: r.disabled_endpoints }, {
      onSuccess: (data) => {
        setDraft(draftOf(data));
        toast.success("Routing saved. New turns use it.");
      },
      onError: (err) => toast.error(errorMessage(err)),
    });

  return (
    <section aria-labelledby="routing-heading" className="space-y-5 rounded-xl border bg-surface p-4" data-testid="routing-card">
      <div className="flex flex-wrap items-center gap-2">
        <h2 id="routing-heading" className="text-body font-semibold">
          Routing
        </h2>
        {r.customised && <span className="rounded-full bg-brand-soft px-2 text-caption text-brand-text">customised</span>}
        {demo && <span className="text-caption text-text-muted">Demo mode uses scripted models; these settings apply in live mode.</span>}
      </div>

      <div className="space-y-2">
        <p className="text-small font-medium" id="profile-label">
          Default profile
        </p>
        <Segmented
          aria-labelledby="profile-label"
          aria-describedby="profile-help"
          value={d.profile}
          onValueChange={(p) => {
            setDraft({ ...d, profile: p as Draft["profile"] });
            setView(p); // show the lists the new default uses; the tabs below never change the default
          }}
        >
          {r.profiles.map((p) => (
            <SegmentedItem key={p} value={p}>
              {PROFILE_TEXT[p] ?? p}
            </SegmentedItem>
          ))}
        </Segmented>
        <p className="text-small text-text-muted" id="profile-help">
          {PROFILE_HELP[d.profile]} Sessions with the Auto model policy use this profile.
        </p>
      </div>

      <div className="space-y-2">
        <p className="text-small font-medium" id="bindings-label">
          Models per role
        </p>
        <p className="text-caption text-text-muted">
          Each profile has its own lists. The first usable model wins; drag or use the arrows to change the order.
        </p>
        <Tabs value={shown} onValueChange={setView}>
          <TabsList aria-labelledby="bindings-label">
            {r.profiles.map((p) => (
              <TabsTrigger key={p} value={p}>
                {PROFILE_TEXT[p] ?? p}
                {p === d.profile && <span className="text-caption font-normal text-text-muted">(default)</span>}
              </TabsTrigger>
            ))}
          </TabsList>
          {r.profiles.map((p) => (
            <TabsContent key={p} value={p} className="pt-1">
              <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
                {r.roles.map((role) => (
                  <BindingList
                    key={role}
                    role={role}
                    models={d.bindings[p]?.[role] ?? []}
                    all={r.models}
                    onChange={(next) => setDraft({ ...d, bindings: { ...d.bindings, [p]: { ...d.bindings[p], [role]: next } } })}
                  />
                ))}
              </div>
            </TabsContent>
          ))}
        </Tabs>
      </div>

      <div className="space-y-2">
        <p className="text-small font-medium">Thresholds</p>
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {NUMBER_FIELDS.map((f) => (
            <div key={f.key} className="space-y-1">
              <Label htmlFor={`th-${f.key}`} className="text-small">
                {f.label}
              </Label>
              <Input
                id={`th-${f.key}`}
                type="number"
                step={f.step}
                min={f.min}
                max={f.max}
                value={String(d.defaults[f.key] as number)}
                onChange={(e) => setDefaults({ [f.key]: Number(e.target.value) } as Partial<Defaults>)}
                className="h-8"
              />
              <p className="text-caption text-text-muted">{f.help}</p>
            </div>
          ))}
        </div>
      </div>

      <div className="space-y-2">
        <p className="text-small font-medium">Run budgets</p>
        <div className="grid gap-3 sm:grid-cols-3">
          {BUDGETS.map(([key, label]) => (
            <fieldset key={key} className="space-y-1.5 rounded-lg border bg-background p-3">
              <legend className="px-1 text-small font-medium">{label}</legend>
              {(
                [
                  ["max_usd", "Max USD", 0.05],
                  ["max_steps", "Max steps", 1],
                  ["max_attempts", "Max attempts", 1],
                ] as const
              ).map(([field, flabel, step]) => (
                <div key={field} className="flex items-center gap-2">
                  <Label htmlFor={`b-${key}-${field}`} className="w-24 shrink-0 text-caption">
                    {flabel}
                  </Label>
                  <Input
                    id={`b-${key}-${field}`}
                    type="number"
                    step={step}
                    min={field === "max_usd" ? 0 : 1}
                    value={String(d.defaults[key][field])}
                    onChange={(e) => setDefaults({ [key]: { ...d.defaults[key], [field]: field === "max_usd" ? e.target.value : Number(e.target.value) } } as Partial<Defaults>)}
                    className="h-7"
                  />
                </div>
              ))}
            </fieldset>
          ))}
        </div>
      </div>

      <div className="space-y-3">
        <div className="flex items-start gap-3">
          <Switch id="confidential" checked={d.confidential_mode} onCheckedChange={(v) => setDraft({ ...d, confidential_mode: v })} />
          <div>
            <Label htmlFor="confidential" className="text-small font-medium">
              Confidential mode
            </Label>
            <p className="text-caption text-text-muted">Use only endpoints that state they do not train on your data; trial endpoints are skipped.</p>
          </div>
        </div>
        <div className="flex items-start gap-3">
          <Switch id="trial" checked={d.allow_trial_endpoints} onCheckedChange={(v) => setDraft({ ...d, allow_trial_endpoints: v })} />
          <div>
            <Label htmlFor="trial" className="text-small font-medium">
              Allow trial endpoints
            </Label>
            <p className="text-caption text-text-muted">Free trial hosts (NVIDIA NIM) are for development: rate-limited and with unknown data terms.</p>
          </div>
        </div>
      </div>

      <div className="flex flex-wrap gap-2 border-t pt-4">
        <Button onClick={onSave} disabled={!dirty || save.isPending}>
          Save
        </Button>
        <Button variant="ghost" onClick={() => setDraft(draftOf(r))} disabled={!dirty}>
          Discard changes
        </Button>
        <Button variant="outline" className="ml-auto" onClick={() => setConfirmReset(true)} disabled={!r.customised || reset.isPending}>
          Reset to file defaults
        </Button>
      </div>

      <AlertDialog open={confirmReset} onOpenChange={setConfirmReset}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Reset routing to the file defaults?</AlertDialogTitle>
            <AlertDialogDescription>
              Your saved profile, model order, thresholds, toggles and disabled endpoints are removed. The values from
              models.yaml, routing.yaml and .env apply again.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              onClick={() =>
                reset.mutate(undefined, {
                  onSuccess: (data) => {
                    setDraft(draftOf(data));
                    toast.success("Routing reset to the file defaults");
                  },
                  onError: (err) => toast.error(errorMessage(err)),
                })
              }
            >
              Reset
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </section>
  );
}
