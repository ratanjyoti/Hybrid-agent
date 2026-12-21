"use client";

import { ArrowLeft } from "lucide-react";
import Link from "next/link";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";

import { ErrorState } from "@/components/common/empty-state";
import { TableSkeleton } from "@/components/common/skeletons";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { errorMessage, type Schemas } from "@/lib/api/client";
import { usePatchProject, useProject, type Project } from "@/lib/api/hooks";

const STAGES = [
  { key: "setup", label: "Setup", hint: "Install dependencies, once per sandbox" },
  { key: "build", label: "Build", hint: "" },
  { key: "lint", label: "Lint", hint: "" },
  { key: "typecheck", label: "Types", hint: "" },
  { key: "test", label: "Tests", hint: "" },
] as const;

type Verify = Record<(typeof STAGES)[number]["key"], string[]> & { test_narrow?: string | null };
type Detected = Partial<Verify> & { source?: string };

/**
 * What an empty stage runs, said once above the boxes (plan 5.10: when nothing is detected the UI says so).
 * Detection runs when the project is imported.
 */
function verifyHint(detected: Detected | undefined): string {
  if (!detected) return "One command per line. An empty stage uses what the agent detects.";
  if (detected.source === "none" || STAGES.every((s) => !detected[s.key]?.length)) {
    return "One command per line. Nothing was detected in this project, so no checks run unless you add them here.";
  }
  const from = detected.source === "agent.yaml" ? "the commands from .agent/agent.yaml" : "the detected commands";
  return `One command per line. An empty stage uses ${from}, shown in grey.`;
}

function Form({ project }: { project: Project }) {
  const patch = usePatchProject(project.id);
  const settings = (project.settings ?? {}) as { verify?: Partial<Verify>; verify_detected?: Detected; network?: string };
  const detected = settings.verify_detected;
  const [name, setName] = useState(project.name);
  const [branch, setBranch] = useState(project.default_branch);
  const [network, setNetwork] = useState(settings.network ?? "bridge");
  const [verify, setVerify] = useState<Record<string, string>>(() =>
    Object.fromEntries(STAGES.map((s) => [s.key, (settings.verify?.[s.key] ?? []).join("\n")])),
  );
  const [error, setError] = useState<string | null>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    const lines = (v: string) =>
      v
        .split("\n")
        .map((l) => l.trim())
        .filter(Boolean);
    // Only the stages with commands: an empty box keeps the detected commands (ADR 0043).
    const override: Schemas["VerifyCommands"] = { test_narrow: settings.verify?.test_narrow ?? null };
    for (const s of STAGES) {
      const commands = lines(verify[s.key]);
      if (commands.length) override[s.key] = commands;
    }
    try {
      await patch.mutateAsync({
        name: name.trim(),
        default_branch: branch.trim(),
        network: network as "bridge" | "none",
        verify: override,
      });
      toast.success("Saved");
    } catch (err) {
      setError(errorMessage(err));
    }
  };

  return (
    <form onSubmit={submit} className="space-y-8">
      <section className="space-y-4 rounded-xl border bg-surface p-5">
        <h2 className="text-section font-semibold">General</h2>
        <div className="grid gap-4 min-[900px]:grid-cols-2">
          <div className="space-y-1.5">
            <Label htmlFor="ps-name">Name</Label>
            <Input id="ps-name" value={name} onChange={(e) => setName(e.target.value)} maxLength={200} />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="ps-branch">Default branch</Label>
            <Input id="ps-branch" value={branch} onChange={(e) => setBranch(e.target.value)} className="font-mono" />
            <p className="text-caption text-text-muted">Merges go into this branch.</p>
          </div>
        </div>
        <fieldset className="space-y-2">
          <legend className="text-small font-medium">Sandbox network</legend>
          {[
            ["bridge", "On", "The agent can install packages and reach the internet."],
            ["none", "Off", "No network inside the sandbox. Safer; installs will fail."],
          ].map(([value, label, hint]) => (
            <label key={value} className="flex items-start gap-2 text-small">
              <input type="radio" name="network" value={value} checked={network === value} onChange={() => setNetwork(value)} className="mt-1 accent-[var(--accent)]" />
              <span>
                <span className="font-medium">{label}</span> <span className="text-text-muted">{hint}</span>
              </span>
            </label>
          ))}
        </fieldset>
      </section>

      <section className="space-y-4 rounded-xl border bg-surface p-5">
        <div>
          <h2 className="text-section font-semibold">Verification commands</h2>
          <p className="text-small text-text-muted">{verifyHint(detected)}</p>
        </div>
        <div className="grid gap-4 min-[900px]:grid-cols-2">
          {STAGES.map((s) => (
            <div key={s.key} className="space-y-1.5">
              <Label htmlFor={`ps-${s.key}`}>{s.label}</Label>
              <Textarea
                id={`ps-${s.key}`}
                value={verify[s.key]}
                onChange={(e) => setVerify((v) => ({ ...v, [s.key]: e.target.value }))}
                rows={2}
                className="font-mono text-code"
                placeholder={detected ? (detected[s.key] ?? []).join("\n") || "Nothing detected" : ""}
              />
              {s.hint && <p className="text-caption text-text-muted">{s.hint}</p>}
            </div>
          ))}
        </div>
      </section>
      {error && <ErrorState message={error} />}
      <div className="flex justify-end">
        <Button type="submit" disabled={patch.isPending}>
          {patch.isPending ? "Saving..." : "Save"}
        </Button>
      </div>
    </form>
  );
}

export function ProjectSettings({ projectId }: { projectId: string }) {
  const project = useProject(projectId);
  return (
    <div className="flex-1 overflow-y-auto">
      <div className="mx-auto w-full max-w-[900px] space-y-6 px-4 py-6 min-[900px]:px-6">
        <Link href="/projects" className="inline-flex items-center gap-1.5 text-small text-text-muted hover:text-text">
          <ArrowLeft className="size-4" aria-hidden /> Projects
        </Link>
        <h1 className="text-title font-semibold">{project.data?.name ?? "Project"} settings</h1>
        {project.isPending ? (
          <TableSkeleton rows={3} />
        ) : project.isError ? (
          <ErrorState message={errorMessage(project.error)} onRetry={() => project.refetch()} />
        ) : (
          <Form key={project.data.updated_at} project={project.data} />
        )}
      </div>
    </div>
  );
}
