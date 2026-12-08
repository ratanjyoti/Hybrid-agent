"use client";

import { FileArchive, GitBranch, Sparkles, Upload } from "lucide-react";
import { useState, type FormEvent, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { errorMessage } from "@/lib/api/client";
import { useCreateProject, useUploadProject, type Project } from "@/lib/api/hooks";
import { cn } from "@/lib/utils";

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

/** New project dialog (plan 7.4): Git URL, Upload zip, Empty with a template. */
export function NewProjectDialog({
  open,
  onOpenChange,
  onCreated,
  initialSource = "empty",
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCreated?: (p: Project) => void;
  initialSource?: Source;
}) {
  const [source, setSource] = useState<Source>(initialSource);
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const [token, setToken] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [template, setTemplate] = useState<string>("fastapi");
  const [error, setError] = useState<string | null>(null);
  const [dragOver, setDragOver] = useState(false);
  const create = useCreateProject();
  const upload = useUploadProject();
  const busy = create.isPending || upload.isPending;

  const [prevOpen, setPrevOpen] = useState(open);
  if (open !== prevOpen) {
    setPrevOpen(open);
    if (open) {
      setSource(initialSource);
      setName("");
      setUrl("");
      setToken("");
      setFile(null);
      setError(null);
    }
  }

  const pickFile = (f: File | null | undefined) => {
    if (!f) return;
    if (!f.name.toLowerCase().endsWith(".zip")) return setError("Choose a .zip file.");
    if (f.size > MAX_ZIP_MB * 1024 * 1024) return setError(`The zip is larger than ${MAX_ZIP_MB} MB.`);
    setError(null);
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
        if (!file) return setError("Choose a zip file.");
        p = await upload.mutateAsync({ name: name.trim() || file.name.replace(/\.zip$/i, ""), file });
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
                <GitBranch className="size-4" aria-hidden /> Git URL
              </TabsTrigger>
              <TabsTrigger value="zip">
                <FileArchive className="size-4" aria-hidden /> Upload zip
              </TabsTrigger>
              <TabsTrigger value="empty">
                <Sparkles className="size-4" aria-hidden /> Empty
              </TabsTrigger>
            </TabsList>
            <TabsContent value="git" className="space-y-3 pt-3">
              {field(
                "np-url",
                "Repository URL",
                <Input id="np-url" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://github.com/owner/repo.git" autoComplete="off" />,
              )}
              {field(
                "np-token",
                "Access token (optional)",
                <Input id="np-token" type="password" value={token} onChange={(e) => setToken(e.target.value)} autoComplete="off" />,
                "For private repositories. Used once for the clone, not stored.",
              )}
            </TabsContent>
            <TabsContent value="zip" className="pt-3">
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
                  "flex cursor-pointer flex-col items-center gap-2 rounded-xl border border-dashed p-6 text-center transition-colors hover:bg-surface-2",
                  dragOver && "border-brand-border bg-brand-soft",
                )}
              >
                <Upload className="size-5 text-text-muted" aria-hidden />
                <span className="text-small">{file ? file.name : "Drop a .zip here or click to choose"}</span>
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
            <Input id="np-name" value={name} onChange={(e) => setName(e.target.value)} placeholder={source === "git" ? nameFromUrl(url) || "my-project" : "my-project"} autoComplete="off" />,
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
              {busy ? "Creating..." : "Create project"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
