"use client";

import { FolderGit2, Loader2, MoreHorizontal, Plus, RotateCcw, Upload } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";

import { EmptyState } from "@/components/common/empty-state";
import { TableSkeleton } from "@/components/common/skeletons";
import { Button } from "@/components/ui/button";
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
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { errorMessage } from "@/lib/api/client";
import { useDeleteProject, useProjects, useRetryImport, type Project } from "@/lib/api/hooks";
import { relativeTime } from "@/lib/format";
import { useUi } from "@/lib/store/ui";

import { NewProjectDialog, type Source } from "./new-project-dialog";

const SOURCE: Record<string, string> = { git: "Git", zip: "Zip", empty: "Template" };

/** A project's name, or a placeholder for one saved empty before names were checked. */
const label = (p: Project) => p.name || "Unnamed project";

function ImportStatus({ p, onUploadAgain }: { p: Project; onUploadAgain: (p: Project) => void }) {
  const retry = useRetryImport();
  if (p.status === "ready") return null;
  if (p.status === "failed") {
    return (
      <span className="flex flex-wrap items-center gap-2 text-caption text-danger-text" role="status">
        {/* Clamped so a long clone error does not widen the Name column. */}
        <span className="line-clamp-2 max-w-[60ch] wrap-anywhere" title={p.error ?? undefined}>
          Import failed{p.error ? `: ${p.error}` : ""}
        </span>
        {p.source_type === "zip" ? (
          // The worker deletes the upload after a failed import, so only a new upload can retry it.
          <Button size="xs" variant="outline" onClick={() => onUploadAgain(p)}>
            <Upload aria-hidden /> Upload the zip again
          </Button>
        ) : (
          <Button
            size="xs"
            variant="outline"
            onClick={() => retry.mutate(p.id, { onError: (err) => toast.error(errorMessage(err)) })}
            disabled={retry.isPending}
          >
            <RotateCcw aria-hidden /> Retry
          </Button>
        )}
      </span>
    );
  }
  return (
    <span className="flex items-center gap-1.5 text-caption text-text-muted" role="status">
      <Loader2 className="size-3.5 animate-spin" aria-hidden /> Importing...
    </span>
  );
}

function Actions({ p, onDelete }: { p: Project; onDelete: () => void }) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="ghost" size="icon" aria-label={`Actions for ${label(p)}`}>
          <MoreHorizontal className="size-4" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        <DropdownMenuItem asChild disabled={p.status !== "ready"}>
          <Link href="/" onClick={() => useUi.getState().setHomeProject(p.id)}>
            Open
          </Link>
        </DropdownMenuItem>
        <DropdownMenuItem asChild>
          <Link href={`/projects/${p.id}`}>Settings</Link>
        </DropdownMenuItem>
        <DropdownMenuItem variant="destructive" onSelect={onDelete}>
          Delete
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

export function ProjectsPage() {
  const projects = useProjects();
  const del = useDeleteProject();
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [preset, setPreset] = useState<{ source: Source; name: string }>({ source: "empty", name: "" });
  const [toDelete, setToDelete] = useState<Project | null>(null);
  const [confirm, setConfirm] = useState("");
  const list = projects.data?.items ?? [];
  const newProject = (source: Source = "empty", name = "") => {
    setPreset({ source, name });
    setOpen(true);
  };
  const uploadAgain = (p: Project) => newProject("zip", p.name);

  return (
    <div className="flex-1 overflow-y-auto">
      <div className="mx-auto w-full max-w-[1100px] space-y-6 px-4 py-6 min-[900px]:px-6">
        <div className="flex items-center justify-between gap-4">
          <h1 className="text-title font-semibold">Projects</h1>
          <Button onClick={() => newProject()}>
            <Plus className="size-4" aria-hidden /> New project
          </Button>
        </div>

        {projects.isPending ? (
          <TableSkeleton />
        ) : list.length === 0 ? (
          <div className="rounded-2xl border bg-surface">
            <EmptyState
              icon={FolderGit2}
              title="Create your first project"
              description="Import a Git repository, upload a zip, or start from a template."
              action={<Button onClick={() => newProject()}>New project</Button>}
            />
          </div>
        ) : (
          <>
            <div className="hidden overflow-hidden rounded-xl border bg-surface min-[900px]:block">
              <table className="w-full text-left text-body">
                <thead className="bg-surface-2 text-small text-text-muted">
                  <tr>
                    <th className="px-4 py-2.5 font-medium">Name</th>
                    <th className="px-4 py-2.5 font-medium whitespace-nowrap">Source</th>
                    <th className="px-4 py-2.5 font-medium whitespace-nowrap">Branch</th>
                    <th className="px-4 py-2.5 font-medium whitespace-nowrap">Last activity</th>
                    <th className="w-12 px-2 py-2.5">
                      <span className="sr-only">Actions</span>
                    </th>
                  </tr>
                </thead>
                <tbody className="divide-y">
                  {list.map((p) => (
                    <tr key={p.id} className="hover:bg-surface-2/60">
                      <td className="px-4 py-3">
                        <div className="flex flex-col gap-1">
                          <Link href={`/projects/${p.id}`} className="font-medium hover:underline">
                            {label(p)}
                          </Link>
                          <ImportStatus p={p} onUploadAgain={uploadAgain} />
                        </div>
                      </td>
                      <td className="px-4 py-3 whitespace-nowrap text-text-muted">{SOURCE[p.source_type] ?? p.source_type}</td>
                      <td className="px-4 py-3 font-mono text-code whitespace-nowrap text-text-muted">{p.default_branch}</td>
                      <td className="px-4 py-3 whitespace-nowrap text-text-muted">{relativeTime(p.updated_at)}</td>
                      <td className="px-2 py-3">
                        <Actions p={p} onDelete={() => setToDelete(p)} />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <ul className="space-y-2 min-[900px]:hidden">
              {list.map((p) => (
                <li key={p.id} className="flex items-start gap-3 rounded-xl border bg-surface p-4">
                  <div className="min-w-0 flex-1 space-y-1">
                    <Link href={`/projects/${p.id}`} className="block truncate font-medium">
                      {label(p)}
                    </Link>
                    <p className="text-caption text-text-muted">
                      {SOURCE[p.source_type] ?? p.source_type} · <span className="font-mono">{p.default_branch}</span> ·{" "}
                      {relativeTime(p.updated_at)}
                    </p>
                    <ImportStatus p={p} onUploadAgain={uploadAgain} />
                  </div>
                  <Actions p={p} onDelete={() => setToDelete(p)} />
                </li>
              ))}
            </ul>
          </>
        )}
      </div>

      <NewProjectDialog
        open={open}
        onOpenChange={setOpen}
        initialSource={preset.source}
        initialName={preset.name}
        onCreated={(p) => useUi.getState().setHomeProject(p.id)}
      />

      <AlertDialog
        open={Boolean(toDelete)}
        onOpenChange={(o) => {
          if (!o) {
            setToDelete(null);
            setConfirm("");
          }
        }}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Delete {toDelete ? label(toDelete) : ""}?</AlertDialogTitle>
            <AlertDialogDescription>
              This deletes the project, its sessions and its workspace. Type the project name to confirm.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <Input value={confirm} onChange={(e) => setConfirm(e.target.value)} aria-label="Project name" autoComplete="off" />
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              variant="destructive"
              disabled={!confirm || confirm !== toDelete?.name || del.isPending}
              onClick={async (e) => {
                e.preventDefault();
                if (!toDelete) return;
                try {
                  await del.mutateAsync({ id: toDelete.id, name: confirm });
                  toast.success("Project deleted");
                  setToDelete(null);
                  setConfirm("");
                  router.refresh();
                } catch (err) {
                  toast.error(errorMessage(err));
                }
              }}
            >
              Delete
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
