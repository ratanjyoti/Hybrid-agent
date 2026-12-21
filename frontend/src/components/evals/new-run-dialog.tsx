"use client";

import { AlertTriangle } from "lucide-react";
import { useRouter } from "next/navigation";
import { useId, useState } from "react";

import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { errorMessage } from "@/lib/api/client";
import { useEvalEstimate, useEvalTasks, useStartEval, type EvalEstimateIn } from "@/lib/api/hooks";
import { usd } from "@/lib/format";
import { cn } from "@/lib/utils";

type Profile = EvalEstimateIn["profiles"][number];

export const DEFAULT_DATASET = "evals/tasks";
const MAX_REPEATS = 10;

/** The whole number in lo..hi that a typed value stands for (blank or not a number: lo). */
function clampInt(text: string, lo: number, hi: number): number {
  const v = Math.trunc(Number(text));
  return Number.isFinite(v) && v >= lo ? Math.min(v, hi) : lo;
}

function inRange(text: string, lo: number, hi: number): boolean {
  const v = Number(text);
  return text.trim() !== "" && Number.isInteger(v) && v >= lo && v <= hi;
}

export const PROFILE_TEXT: Record<string, string> = {
  hybrid: "Hybrid",
  frontier_only: "Frontier only",
  open_only: "Open only",
};
const PROFILES: { value: Profile; help: string }[] = [
  { value: "hybrid", help: "open models code, frontier models plan, review and rescue" },
  { value: "frontier_only", help: "frontier models for every coding step (the baseline)" },
  { value: "open_only", help: "open models only" },
];

/**
 * New evaluation run (plan 7.4, 15): dataset, profiles, tasks, repeats, a required cost cap and the estimate. Against
 * real models the owner has to tick the approval of the estimate before Start is enabled.
 */
export function NewRunDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (o: boolean) => void }) {
  const router = useRouter();
  const ids = useId();
  const [dataset, setDataset] = useState(DEFAULT_DATASET);
  const [datasetDraft, setDatasetDraft] = useState(DEFAULT_DATASET);
  const tasks = useEvalTasks(dataset);
  const start = useStartEval();
  const [profiles, setProfiles] = useState<Profile[]>(["hybrid", "frontier_only"]);
  const [limit, setLimit] = useState<string | null>(null); // null: every task of the dataset
  const [repeats, setRepeats] = useState("1");
  const [cap, setCap] = useState("");
  const [approved, setApproved] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const taskCount = tasks.data?.tasks.length;
  const max = taskCount || 10;
  const limitText = limit ?? String(max);
  // The request uses the nearest allowed value; the field is flagged until it shows that value (QA pages-config-11).
  const n = clampInt(limitText, 1, max);
  const r = clampInt(repeats, 1, MAX_REPEATS);
  const limitOk = inRange(limitText, 1, max);
  const repeatsOk = inRange(repeats, 1, MAX_REPEATS);
  const q: EvalEstimateIn = { dataset, profiles, limit: n, repeats: r };
  const est = useEvalEstimate(q, open);
  const live = est.data ? est.data.llm_mode !== "fake" : false;
  const capNum = Number(cap);
  const capOk = cap.trim() !== "" && Number.isFinite(capNum) && capNum > 0;
  const canStart =
    profiles.length > 0 &&
    limitOk &&
    repeatsOk &&
    capOk &&
    !tasks.isError &&
    taskCount !== 0 &&
    est.isSuccess &&
    (!live || approved) &&
    !start.isPending;

  const toggle = (p: Profile, on: boolean) => {
    setApproved(false);
    setProfiles((cur) => (on ? PROFILES.map((x) => x.value).filter((x) => x === p || cur.includes(x)) : cur.filter((x) => x !== p)));
  };

  // The dataset is applied when the field is left, not on every key: a half-typed folder is not worth an error.
  const applyDataset = () => {
    const next = datasetDraft.trim() || DEFAULT_DATASET;
    setDatasetDraft(next);
    if (next === dataset) return;
    setDataset(next);
    setLimit(null);
    setApproved(false);
  };

  const submit = () => {
    setError(null);
    start.mutate(
      { ...q, max_usd: cap, approved_estimate_usd: live ? String(est.data!.estimate_usd) : undefined },
      {
        onSuccess: (run) => {
          onOpenChange(false);
          router.push(`/evals/${run.id}`);
        },
        onError: (err) => setError(errorMessage(err)),
      },
    );
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-lg" data-testid="new-eval-dialog">
        <DialogHeader>
          <DialogTitle>New evaluation run</DialogTitle>
          <DialogDescription>
            Each task runs in a fresh copy of its repo under every profile you pick; hidden tests decide whether it is
            resolved.
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-1">
          <Label htmlFor={`${ids}-dataset`} className="text-small">
            Dataset
          </Label>
          <Input
            id={`${ids}-dataset`}
            value={datasetDraft}
            spellCheck={false}
            autoComplete="off"
            aria-invalid={tasks.isError || taskCount === 0}
            aria-describedby={`${ids}-dataset-help`}
            onChange={(e) => setDatasetDraft(e.target.value)}
            onBlur={applyDataset}
            onKeyDown={(e) => {
              if (e.key === "Enter") applyDataset();
            }}
          />
          <p
            id={`${ids}-dataset-help`}
            className={cn("text-caption", tasks.isError || taskCount === 0 ? "text-danger-text" : "text-text-muted")}
            data-testid="eval-dataset-help"
          >
            {tasks.isError
              ? errorMessage(tasks.error)
              : taskCount === 0
                ? "No task files in this folder."
                : taskCount !== undefined
                  ? `A folder under evals/ with task files: ${taskCount} ${taskCount === 1 ? "task" : "tasks"}.`
                  : "A folder under evals/ with task files."}
          </p>
        </div>

        <fieldset className="space-y-2">
          <legend className="text-small font-medium">Profiles to compare</legend>
          {PROFILES.map((p) => (
            <div key={p.value} className="flex items-start gap-2">
              <Checkbox
                id={`${ids}-${p.value}`}
                checked={profiles.includes(p.value)}
                onCheckedChange={(v) => toggle(p.value, v === true)}
                className="mt-0.5"
              />
              <Label htmlFor={`${ids}-${p.value}`} className="block text-small leading-5 font-normal">
                <span className="font-medium">{PROFILE_TEXT[p.value]}</span>
                <span className="text-text-muted">: {p.help}</span>
              </Label>
            </div>
          ))}
          {profiles.length < 2 && <p className="text-caption text-text-muted">Pick two profiles for a paired comparison.</p>}
        </fieldset>

        <div className="grid grid-cols-3 gap-3">
          <div className="space-y-1">
            <Label htmlFor={`${ids}-limit`} className="text-small">
              Tasks
            </Label>
            <Input
              id={`${ids}-limit`}
              type="number"
              min={1}
              max={max}
              step={1}
              value={limitText}
              aria-invalid={!limitOk}
              aria-describedby={limitOk ? undefined : `${ids}-limit-help`}
              onChange={(e) => {
                setLimit(e.target.value);
                setApproved(false);
              }}
              onBlur={() => setLimit((cur) => (cur === null ? null : String(n)))}
            />
            {!limitOk && (
              <p id={`${ids}-limit-help`} className="text-caption text-danger-text">
                Use 1 to {max}.
              </p>
            )}
          </div>
          <div className="space-y-1">
            <Label htmlFor={`${ids}-repeats`} className="text-small">
              Repeats
            </Label>
            <Input
              id={`${ids}-repeats`}
              type="number"
              min={1}
              max={MAX_REPEATS}
              step={1}
              value={repeats}
              aria-invalid={!repeatsOk}
              aria-describedby={repeatsOk ? undefined : `${ids}-repeats-help`}
              onChange={(e) => {
                setRepeats(e.target.value);
                setApproved(false);
              }}
              onBlur={() => setRepeats(String(r))}
            />
            {!repeatsOk && (
              <p id={`${ids}-repeats-help`} className="text-caption text-danger-text">
                Use 1 to {MAX_REPEATS}.
              </p>
            )}
          </div>
          <div className="space-y-1">
            <Label htmlFor={`${ids}-cap`} className="text-small">
              Cost cap (USD)
            </Label>
            <Input
              id={`${ids}-cap`}
              type="number"
              min={0.01}
              step="0.01"
              required
              aria-invalid={cap !== "" && !capOk}
              placeholder="e.g. 20"
              value={cap}
              onChange={(e) => {
                setCap(e.target.value);
                setApproved(false); // the approval covers spending up to this cap
              }}
            />
          </div>
        </div>

        <div className="space-y-2 rounded-lg border bg-surface-2/60 p-3 text-small" aria-live="polite" data-testid="eval-estimate">
          {profiles.length === 0 ? (
            // The estimate query does not run without a profile, so it would stay "pending" for good.
            <p className="text-text-muted">Pick at least one profile to see the estimate.</p>
          ) : est.isPending ? (
            <p className="text-text-muted">Estimating...</p>
          ) : est.isError ? (
            <p className="text-danger-text">{errorMessage(est.error)}</p>
          ) : (
            <>
              <p>
                <span className="font-medium">
                  {est.data.runs} task runs, estimated {usd(est.data.estimate_usd, 2)}
                </span>{" "}
                <span className="text-text-muted">
                  ({Object.entries(est.data.per_profile_usd)
                    .map(([p, v]) => `${PROFILE_TEXT[p] ?? p} ${usd(v, 2)}`)
                    .join(", ")}
                  )
                </span>
              </p>
              <p className="text-caption text-text-muted">
                {live
                  ? "Real models: a rough, high estimate. The run stops at the cap and skips the rest."
                  : "Demo mode: scripted models apply each task's reference solution; nothing is spent."}
              </p>
              {capOk && Number(est.data.estimate_usd) > capNum && (
                <p className="flex items-center gap-1.5 text-caption text-warning-text">
                  <AlertTriangle className="size-3.5" aria-hidden /> The estimate is above the cap: some tasks will be skipped.
                </p>
              )}
              {live && (
                <div className="flex items-start gap-2 border-t pt-2">
                  <Checkbox id={`${ids}-ok`} checked={approved} onCheckedChange={(v) => setApproved(v === true)} className="mt-0.5" />
                  <Label htmlFor={`${ids}-ok`} className="block text-small leading-5 font-normal">
                    I approve this estimate and spending up to the cap on real models.
                  </Label>
                </div>
              )}
            </>
          )}
        </div>

        {error && (
          <p role="alert" className="rounded-lg bg-danger-soft px-3 py-2 text-small text-danger-text">
            {error}
          </p>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button onClick={submit} disabled={!canStart}>
            Start run
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
