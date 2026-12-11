"use client";

import { createContext, useContext, useMemo, useState, type ReactNode } from "react";
import { toast } from "sonner";

import { ApiError, errorMessage } from "@/lib/api/client";
import { useMerge, useRevertFile, useUndo } from "@/lib/api/hooks";

import { useConfirm, type ConfirmRequest } from "./confirm";
import { PushDialog } from "./push-dialog";

export interface WorkspaceActions {
  undo: () => void;
  merge: () => void;
  push: () => void;
  revert: (path: string) => void;
  confirm: (r: ConfirmRequest) => void;
  sessionId: string;
  running: boolean;
}

const Ctx = createContext<WorkspaceActions | null>(null);

export function useWorkspaceActions(): WorkspaceActions {
  const v = useContext(Ctx);
  if (!v) throw new Error("useWorkspaceActions outside WorkspaceActionsProvider");
  return v;
}

/** Undo, merge, push and revert with their dialogs and 409 handling (plan 7.4, ADR 0005, ADR 0020). */
export function WorkspaceActionsProvider({
  sessionId,
  running,
  branch,
  children,
}: {
  sessionId: string;
  running: boolean;
  branch: string;
  children: ReactNode;
}) {
  const [confirm, dialog] = useConfirm();
  const undo = useUndo(sessionId);
  const merge = useMerge(sessionId);
  const revert = useRevertFile(sessionId);
  const [pushOpen, setPushOpen] = useState(false);

  const value = useMemo<WorkspaceActions>(() => {
    const doRevert = async (path: string, force: boolean) => {
      try {
        await revert.mutateAsync({ path, force });
        toast.success(`Reverted ${path}`);
      } catch (err) {
        if (err instanceof ApiError && err.code === "agent_running" && !force) {
          confirm({
            title: "The agent is still working",
            description: `Reverting ${path} now may confuse the agent. Revert anyway?`,
            action: "Revert anyway",
            destructive: true,
            onConfirm: () => doRevert(path, true),
          });
          return;
        }
        toast.error(errorMessage(err));
      }
    };
    return {
      sessionId,
      running,
      confirm,
      push: () => setPushOpen(true),
      revert: (path) =>
        confirm({
          title: `Revert ${path}?`,
          description: "The file goes back to how it was when the session started. Other files are not touched.",
          action: "Revert file",
          destructive: true,
          onConfirm: () => doRevert(path, false),
        }),
      undo: () =>
        confirm({
          title: "Undo the last task?",
          description: "The session's files go back to the previous checkpoint. Uncommitted changes are lost.",
          action: "Undo last task",
          destructive: true,
          onConfirm: async () => {
            try {
              await undo.mutateAsync();
              toast.success("Undone");
            } catch (err) {
              toast.error(errorMessage(err));
            }
          },
        }),
      merge: () =>
        confirm({
          title: "Merge into the main branch?",
          description: (
            <>
              The changes on <code className="font-mono">{branch}</code> are committed and merged into the project&apos;s default branch.
            </>
          ),
          action: "Merge",
          onConfirm: async () => {
            try {
              const res = await merge.mutateAsync();
              toast.success(`Merged into ${res.branch}`);
            } catch (err) {
              toast.error(errorMessage(err));
            }
          },
        }),
    };
  }, [sessionId, running, branch, confirm, undo, merge, revert]);

  return (
    <Ctx.Provider value={value}>
      {children}
      {dialog}
      <PushDialog sessionId={sessionId} open={pushOpen} onOpenChange={setPushOpen} />
    </Ctx.Provider>
  );
}
