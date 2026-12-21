"use client";

import { FolderUp, GitBranch, Sparkles, Upload } from "lucide-react";
import { useState, type FormEvent, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { errorMessage } from "@/lib/api/client";
import { useCreateProject, useProjects, useUploadProject, type Project } from "@/lib/api/hooks";
import { cn } from "@/lib/utils";
import { keepPath, zipFolder } from "@/lib/zip";

const MAX_ZIP_MB = 200;

export const TEMPLATES = [
  { value: "fastapi", label: "FastAPI service", hint: "Python API with one route and a test" },
  { value: "nextjs", label: "Next.js app", hint: "React app with TypeScript" },
  { value: "pylib", label: "Python library", hint: "Package with pytest" },
  { value: "blank", label: "Blank", hint: "Just a README" },
] as const;

export type Source = "git" | "zip" | "empty";

function nameFromUrl(url: string): string {
  const last = url.trim().replace(/\/+$/, "").split(/[/:]/).pop() ?? "";
  return last.replace(/\.git$/, "");
}

/** New project dialog (plan 7.4): a Git repository, a folder or zip (ADR 0020: a folder is zipped in the browser), or a template. */
export function NewProjectDialog({
  open,
  onOpenChange,
  onCreated,
  initialSource = "empty",
  initialName = "",
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCreated?: (p: Project) => void;
  initialSource?: Source;
  /** Prefills the name, e.g. when a failed zip import is uploaded again. */
  initialName?: string;
}) {
  const [source, setSource] = useState<Source>(initialSource);
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const [token, setToken] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [folder, setFolder] = useState<{ name: string; files: File[] } | null>(null);
  const [packing, setPacking] = useState(false);
  const [template, setTemplate] = useState<string>("fastapi");
  const [error, setError] = useState<string | null>(null);
  const [dragOver, setDragOver] = useState(false);
  const create = useCreateProject();
  const upload = useUploadProject();
  const projects = useProjects();
  const busy = create.isPending || upload.isPending || packing;
  // Names need not be unique, but two projects with one name look the same everywhere, so say so (not a block).
  // A failed import is marked as such in every list, so reusing its name (Upload the zip again) is fine.
  const finalName = (name.trim() || (source === "git" ? nameFromUrl(url) : "")).toLowerCase();
  const nameTaken =
    Boolean(finalName) &&
    (projects.data?.items ?? []).some((p) => p.status !== "failed" && p.name.toLowerCase() === finalName);

  const [prevOpen, setPrevOpen] = useState(open);
  if (open !== prevOpen) {
    setPrevOpen(open);
    if (open) {
      setSource(initialSource);
      setName(initialName);
      setUrl("");
      setToken("");
      setFile(null);
      setFolder(null);
      setError(null);
    }
  }

  const pickFolder = (list: FileList | null) => {
    const files = Array.from(list ?? []);
    if (!files.length) return;
    const top = (files[0].webkitRelativePath || "").split("/")[0] || "folder";
    const kept = files.filter((f) => keepPath(f.webkitRelativePath || f.name));
    if (!kept.length) return setError("That folder has no files to upload.");
    const bytes = kept.reduce((n, f) => n + f.size, 0);
    if (bytes > MAX_ZIP_MB * 4 * 1024 * 1024) return setError(`The folder is too large (over ${MAX_ZIP_MB * 4} MB without node_modules and .git).`);
    setError(null);
    setFile(null);
    setFolder({ name: top, files });
    if (!name) setName(top);
  };

  const pickFile = (f: File | null | undefined) => {
    if (!f) return;
    if (!f.name.toLowerCase().endsWith(".zip")) return setError("Choose a .zip file.");
    if (f.size > MAX_ZIP_MB * 1024 * 1024) return setError(`The zip is larger than ${MAX_ZIP_MB} MB.`);
    setError(null);
    setFolder(null);
    setFile(f);
    if (!name) setName(f.name.replace(/\.zip$/i, ""));
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      let p: Project;
      if (source === "git") {
        if (!url.trim()) return setError("Enter the repository URL.");
        p = await create.mutateAsync({
          name: name.trim() || nameFromUrl(url) || "project",
          source: { type: "git", url: url.trim(), token: token || null },
        });
      } else if (source === "zip") {
        let zip = file;
        if (folder) {
          setPacking(true);
          try {
            const packed = await zipFolder(folder.files);
            if (packed.blob.size > MAX_ZIP_MB * 1024 * 1024) return setError(`The zipped folder is larger than ${MAX_ZIP_MB} MB.`);
            zip = new File([packed.blob], `${packed.name}.zip`, { type: "application/zip" });
          } finally {
            setPacking(false);
          }
        }
        if (!zip) return setError("Choose a folder or a zip file.");
        p = await upload.mutateAsync({ name: name.trim() || zip.name.replace(/\.zip$/i, ""), file: zip });
      } else {
        if (!name.trim()) return setError("Give the project a name.");
        p = await create.mutateAsync({
          name: name.trim(),
          source: { type: "empty", template: template as "blank" | "nextjs" | "fastapi" | "pylib" },
        });
      }
      onOpenChange(false);
      onCreated?.(p);
    } catch (err) {
      setError(errorMessage(err));
    }
  };

  const field = (id: string, label: string, input: ReactNode, hint?: string) => (
    <div className="space-y-1.5">
      <Label htmlFor={id}>{label}</Label>
      {input}
      {hint && <p className="text-caption text-text-muted">{hint}</p>}
    </div>
  );

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-[520px]">
        <DialogHeader>
          <DialogTitle>New project</DialogTitle>
          <DialogDescription>Import code or start from a template. The agent works on its own branch.</DialogDescription>
        </DialogHeader>
        <form onSubmit={submit} className="space-y-4" noValidate>
          <Tabs value={source} onValueChange={(v) => setSource(v as Source)}>
            <TabsList className="grid w-full grid-cols-3">
              <TabsTrigger value="git">
                <GitBranch className="size-4 max-[400px]:hidden" aria-hidden /> GitHub repo
              </TabsTrigger>
              <TabsTrigger value="zip">
                <FolderUp className="size-4 max-[400px]:hidden" aria-hidden /> Folder or zip
              </TabsTrigger>
              <TabsTrigger value="empty">
                <Sparkles className="size-4 max-[400px]:hidden" aria-hidden /> Template
              </TabsTrigger>
            </TabsList>
            <TabsContent value="git" className="space-y-3 pt-3">
              {field(
                "np-url",
                "Repository URL",
                <Input id="np-url" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://github.com/owner/repo.git" autoComplete="off" maxLength={500} />,
              )}
              {field(
                "np-token",
                "Access token (optional)",
                <Input id="np-token" type="password" value={token} onChange={(e) => setToken(e.target.value)} autoComplete="off" />,
                "For private repositories. Used once for the clone, not stored.",
              )}
            </TabsContent>
            <TabsContent value="zip" className="space-y-3 pt-3">
              <label
                htmlFor="np-folder"
                className={cn(
                  "flex cursor-pointer items-center gap-3 rounded-xl border p-4 transition-colors hover:bg-surface-2 has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-offset-2 has-[:focus-visible]:outline-[var(--focus-ring)]",
                  folder && "border-brand-border bg-brand-soft hover:bg-brand-soft",
                )}
              >
                <FolderUp className="size-5 shrink-0 text-text-muted" aria-hidden />
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-small font-medium">
                    {folder ? `${folder.name} · ${folder.files.filter((f) => keepPath(f.webkitRelativePath || f.name)).length} files` : "Choose a folder"}
                  </span>
                  <span className="block text-caption text-text-muted">Zipped in your browser. node_modules, .git and .env files are left out.</span>
                </span>
                <input
                  id="np-folder"
                  type="file"
                  className="sr-only"
                  multiple
                  {...({ webkitdirectory: "", directory: "" } as Record<string, string>)}
                  onChange={(e) => pickFolder(e.target.files)}
                />
              </label>
              <p className="text-center text-caption text-text-muted">or</p>
              <label
                htmlFor="np-zip"
                onDragOver={(e) => {
                  e.preventDefault();
                  setDragOver(true);
                }}
                onDragLeave={() => setDragOver(false)}
                onDrop={(e) => {
                  e.preventDefault();
                  setDragOver(false);
                  pickFile(e.dataTransfer.files[0]);
                }}
                className={cn(
                  "flex cursor-pointer flex-col items-center gap-2 rounded-xl border border-dashed p-6 text-center transition-colors hover:bg-surface-2 has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-offset-2 has-[:focus-visible]:outline-[var(--focus-ring)]",
                  dragOver && "border-brand-border bg-brand-soft",
                )}
              >
                <Upload className="size-5 text-text-muted" aria-hidden />
                <span className="text-small">{file ? file.name : "Drop a .zip here or click to choose one"}</span>
                <span className="text-caption text-text-muted">Up to {MAX_ZIP_MB} MB</span>
                <input id="np-zip" type="file" accept=".zip,application/zip" className="sr-only" onChange={(e) => pickFile(e.target.files?.[0])} />
              </label>
            </TabsContent>
            <TabsContent value="empty" className="pt-3">
              <fieldset>
                <legend className="mb-2 text-small font-medium">Template</legend>
                <div className="grid grid-cols-2 gap-2" role="radiogroup">
                  {TEMPLATES.map((t) => (
                    <label
                      key={t.value}
                      className={cn(
                        "flex cursor-pointer flex-col gap-0.5 rounded-xl border p-3 transition-colors hover:bg-surface-2 has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-offset-2 has-[:focus-visible]:outline-[var(--focus-ring)]",
                        template === t.value && "border-brand-border bg-brand-soft hover:bg-brand-soft",
                      )}
                    >
                      <input
                        type="radio"
                        name="template"
                        value={t.value}
                        checked={template === t.value}
                        onChange={() => setTemplate(t.value)}
                        className="sr-only"
                      />
                      <span className="text-small font-medium">{t.label}</span>
                      <span className="text-caption text-text-muted">{t.hint}</span>
                    </label>
                  ))}
                </div>
              </fieldset>
            </TabsContent>
          </Tabs>
          {field(
            "np-name",
            source === "empty" ? "Name" : "Name (optional)",
            <Input
              id="np-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder={source === "git" ? nameFromUrl(url) || "my-project" : "my-project"}
              autoComplete="off"
              maxLength={200}
              aria-describedby={nameTaken ? "np-name-taken" : undefined}
            />,
          )}
          {nameTaken && (
            <p id="np-name-taken" className="-mt-2 text-caption text-warning-text">
              A project with this name already exists.
            </p>
          )}
          {error && (
            <p role="alert" className="rounded-lg bg-danger-soft px-3 py-2 text-small text-danger-text">
              {error}
            </p>
          )}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={busy}>
              {packing ? "Zipping folder..." : busy ? "Creating..." : "Create project"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
