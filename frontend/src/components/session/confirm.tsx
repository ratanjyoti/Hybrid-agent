"use client";

import { useState, type ReactNode } from "react";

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

export interface ConfirmRequest {
  title: string;
  description: ReactNode;
  action: string;
  destructive?: boolean;
  onConfirm: () => void | Promise<void>;
}

/** One confirm dialog driven by state: `const [ask, dialog] = useConfirm()`; `ask({...})`; render `dialog`. */
export function useConfirm(): [(r: ConfirmRequest) => void, ReactNode] {
  const [req, setReq] = useState<ConfirmRequest | null>(null);
  const [busy, setBusy] = useState(false);
  const dialog = (
    <AlertDialog open={Boolean(req)} onOpenChange={(o) => !o && !busy && setReq(null)}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{req?.title}</AlertDialogTitle>
          <AlertDialogDescription>{req?.description}</AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel disabled={busy}>Cancel</AlertDialogCancel>
          <AlertDialogAction
            variant={req?.destructive ? "destructive" : "default"}
            disabled={busy}
            onClick={async (e) => {
              e.preventDefault();
              if (!req) return;
              setBusy(true);
              try {
                await req.onConfirm();
              } finally {
                setBusy(false);
                // onConfirm may have asked a follow-up question (409 agent_running: "Revert anyway?"); keep that one.
                setReq((cur) => (cur === req ? null : cur));
              }
            }}
          >
            {req?.action}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
  return [setReq, dialog];
}
