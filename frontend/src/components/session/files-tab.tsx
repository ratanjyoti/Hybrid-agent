"use client";

import { ChevronRight, File, FileLock2, Folder, FolderOpen, Pencil, Search } from "lucide-react";
import dynamic from "next/dynamic";
import { useEffect, useMemo, useState } from "react";
import { toast } from "sonner";

import { ErrorState } from "@/components/common/empty-state";
import { ListSkeleton } from "@/components/common/skeletons";
import { Button } from "@/components/ui/button";
import { ApiError, errorMessage } from "@/lib/api/client";
import { useFile, useFileList, useSaveFile, useTree, type TreeEntry } from "@/lib/api/hooks";
import { fuzzyFilter } from "@/lib/fuzzy";
import { useUi } from "@/lib/store/ui";
import { cn } from "@/lib/utils";

import { useWorkspaceActions } from "./actions";

const CodeEditor = dynamic(() => import("./monaco").then((m) => m.CodeEditor), {
  ssr: false,
  loading: () => <div className="p-4 text-small text-text-muted">Loading the editor...</div>,
});

function size(bytes: number | null | undefined): string {
  if (bytes == null) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

function Dir({
  sessionId,
  path,
  depth,
  selected,
  onSelect,
}: {
  sessionId: string;
  path: string;
  depth: number;
  selected: string | null;
  onSelect: (p: string) => void;
}) {
  const tree = useTree(sessionId, path);
  const [open, setOpen] = useState<Record<string, boolean>>({});
  if (tree.isPending) return <div style={{ paddingLeft: depth * 12 + 8 }}><ListSkeleton rows={2} /></div>;
  if (tree.isError) return <p className="px-2 text-caption text-danger-text">{errorMessage(tree.error)}</p>;
  const entries = [...tree.data.children].sort((a, b) => (a.type === b.type ? a.name.localeCompare(b.name) : a.type === "dir" ? -1 : 1));
  return (
    <ul role={depth === 0 ? "tree" : "group"} aria-label={depth === 0 ? "Files" : undefined}>
      {entries.map((e: TreeEntry) => {
        const isDir = e.type === "dir";
        const expanded = Boolean(open[e.path]);
        return (
          <li key={e.path} role="treeitem" aria-expanded={isDir ? expanded : undefined} aria-selected={e.path === selected}>
            <button
              type="button"
              onClick={() => (isDir ? setOpen((o) => ({ ...o, [e.path]: !o[e.path] })) : onSelect(e.path))}
              style={{ paddingLeft: depth * 12 + 6 }}
              className={cn(
                "flex h-7 w-full items-center gap-1.5 rounded-md pr-2 text-left text-small hover:bg-surface-2",
                e.path === selected && "bg-surface-3 hover:bg-surface-3",
              )}
            >
              {isDir ? (
                <>
                  <ChevronRight className={cn("size-3.5 shrink-0 text-text-muted transition-transform", expanded && "rotate-90")} aria-hidden />
                  {expanded ? <FolderOpen className="size-4 shrink-0 text-text-muted" aria-hidden /> : <Folder className="size-4 shrink-0 text-text-muted" aria-hidden />}
                </>
              ) : (
                <>
                  <span className="w-3.5 shrink-0" />
                  {e.secret ? <FileLock2 className="size-4 shrink-0 text-warning-text" aria-label="Secret file" /> : <File className="size-4 shrink-0 text-text-muted" aria-hidden />}
                </>
              )}
              <span className="truncate">{e.name}</span>
            </button>
            {isDir && expanded && <Dir sessionId={sessionId} path={e.path} depth={depth + 1} selected={selected} onSelect={onSelect} />}
          </li>
        );
      })}
      {tree.data.truncated && <li className="px-2 text-caption text-text-muted">More files are not shown.</li>}
    </ul>
  );
}

function Viewer({ sessionId, path }: { sessionId: string; path: string }) {
  const file = useFile(sessionId, path);
  const save = useSaveFile(sessionId);
  const actions = useWorkspaceActions();
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  // The file's hash when editing started: the file refetches when the agent changes files, and a save must still
  // be refused (stale_file) if the agent changed this one meanwhile.
  const [base, setBase] = useState<string | null>(null);
  const [conflict, setConflict] = useState<string | null>(null);

  if (file.isPending) return <div className="p-3"><ListSkeleton rows={8} /></div>;
  if (file.isError) {
    const secret = file.error instanceof ApiError && file.error.code === "secret_file";
    return <div className="p-3">{secret ? <p className="text-small text-text-muted">This looks like a secret file, so its content is not shown.</p> : <ErrorState message={errorMessage(file.error)} onRetry={() => file.refetch()} />}</div>;
  }
  const f = file.data;
  if (f.too_large) return <p className="p-4 text-small text-text-muted">This file is too large to show ({size(f.size)}).</p>;
  if (f.binary) return <p className="p-4 text-small text-text-muted">This is a binary file ({size(f.size)}).</p>;

  const doSave = async (force: boolean) => {
    setConflict(null);
    try {
      await save.mutateAsync({ path, content: draft, base_hash: force ? null : base, force });
      toast.success("Saved");
      setEditing(false);
    } catch (err) {
      if (err instanceof ApiError && err.code === "agent_running") {
        actions.confirm({
          title: "The agent is still working",
          description: "Saving now may conflict with the agent's own edits. Save anyway?",
          action: "Save anyway",
          onConfirm: () => doSave(true),
        });
      } else if (err instanceof ApiError && err.code === "stale_file") {
        setConflict("The file changed since you opened it (the agent may have edited it).");
      } else {
        toast.error(errorMessage(err));
      }
    }
  };

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex items-center gap-2 border-b px-3 py-1.5">
        <span className="min-w-0 flex-1 truncate font-mono text-code" title={path}>
          {path}
        </span>
        {editing ? (
          <>
            <Button size="sm" variant="ghost" onClick={() => { setEditing(false); setConflict(null); }}>
              Cancel
            </Button>
            <Button size="sm" onClick={() => doSave(false)} disabled={save.isPending || draft === f.content}>
              {save.isPending ? "Saving..." : "Save"}
            </Button>
          </>
        ) : (
          <Button
            size="sm"
            variant="outline"
            onClick={() => {
              setDraft(f.content ?? "");
              setBase(f.sha256 ?? null);
              setEditing(true);
            }}
          >
            <Pencil aria-hidden /> Edit
          </Button>
        )}
      </div>
      {conflict && (
        <div role="alert" className="flex flex-wrap items-center gap-2 border-b bg-warning-soft px-3 py-2 text-small text-warning-text">
          {conflict}
          <Button size="xs" variant="outline" onClick={() => { setEditing(false); setConflict(null); void file.refetch(); }}>
            Reload
          </Button>
          <Button size="xs" variant="outline" onClick={() => doSave(true)}>
            Overwrite
          </Button>
        </div>
      )}
      <div className="min-h-0 flex-1">
        <CodeEditor
          path={path}
          value={editing ? draft : (f.content ?? "")}
          language={f.language}
          readOnly={!editing}
          onChange={setDraft}
        />
      </div>
    </div>
  );
}

/** Files tab (plan 7.4): lazy tree with filter; Monaco viewer; Edit / Save / Cancel. */
export function FilesTab({ sessionId }: { sessionId: string }) {
  const focusPath = useUi((s) => s.focusPath);
  const clearFocus = useUi((s) => s.clearFocusPath);
  const [selected, setSelected] = useState<string | null>(null);
  const [filter, setFilter] = useState("");
  const list = useFileList(sessionId, Boolean(filter));
  const matches = useMemo(() => (filter ? fuzzyFilter(filter, list.data?.files ?? [], 100) : []), [filter, list.data]);

  useEffect(() => {
    if (focusPath) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- "Open file" selects the file once
      setSelected(focusPath);
      clearFocus();
    }
  }, [focusPath, clearFocus]);

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex max-h-[45%] shrink-0 flex-col border-b">
        <label className="relative m-2 block">
          <span className="sr-only">Filter files</span>
          <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-text-muted" aria-hidden />
          <input
            type="search"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
            placeholder="Filter files"
            className="h-8 w-full rounded-lg border bg-surface pr-2 pl-8 text-small placeholder:text-text-muted"
          />
        </label>
        <div className="min-h-0 overflow-y-auto px-1.5 pb-2">
          {filter ? (
            matches.length ? (
              <ul aria-label="Matching files">
                {matches.map((p) => (
                  <li key={p}>
                    <button
                      type="button"
                      onClick={() => setSelected(p)}
                      className={cn("flex h-7 w-full items-center gap-1.5 rounded-md px-2 text-left text-small hover:bg-surface-2", p === selected && "bg-surface-3")}
                    >
                      <File className="size-4 shrink-0 text-text-muted" aria-hidden />
                      <span className="truncate font-mono text-code">{p}</span>
                    </button>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="px-2 text-small text-text-muted">{list.isPending ? "Loading..." : "No files match."}</p>
            )
          ) : (
            <Dir sessionId={sessionId} path="." depth={0} selected={selected} onSelect={setSelected} />
          )}
        </div>
      </div>
      <div className="min-h-0 flex-1">
        {selected ? (
          <Viewer key={selected} sessionId={sessionId} path={selected} />
        ) : (
          <p className="p-4 text-small text-text-muted">Choose a file to view it.</p>
        )}
      </div>
    </div>
  );
}
