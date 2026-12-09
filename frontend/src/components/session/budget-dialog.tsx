"use client";

import { Wallet } from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { usd } from "@/lib/format";
import type { NoteItem, TranscriptState } from "@/lib/transcript/reducer";

const NAME: Record<string, string> = { run: "run", task: "task", session: "session", month: "monthly" };
const WHERE: Record<string, { text: string; href?: string; link?: string }> = {
  run: { text: "Raise the run budget on the Models page (Routing, Run budgets).", href: "/models", link: "Open Models" },
  task: { text: "Raise TASK_BUDGET_USD in .env, then restart the stack (scripts/dev.sh up)." },
  session: { text: "Raise SESSION_BUDGET_USD in .env and restart the stack, or start a new session." },
  month: { text: "Raise MONTHLY_BUDGET_USD in .env and restart the stack, or wait for next month." },
};

/**
 * Budget reached (plan 7.7): a dialog naming the budget, the spend and where to raise it. It opens for a
 * `budget_reached` error that arrives while the page is open, not for old ones replayed from history.
 */
export function BudgetDialog({ state, loaded }: { state: TranscriptState; loaded: boolean }) {
  const baseline = useRef<number | null>(null);
  const [shown, setShown] = useState<NoteItem | null>(null);
  const [dismissed, setDismissed] = useState(0);

  useEffect(() => {
    if (loaded && baseline.current === null) baseline.current = state.lastSeq;
  }, [loaded, state.lastSeq]);

  useEffect(() => {
    if (baseline.current === null) return;
    const latest = [...state.items]
      .reverse()
      .find((i): i is NoteItem => i.kind === "error" && (i as NoteItem).data.code === "budget_reached");
    if (latest && latest.seq > baseline.current && latest.seq > dismissed && shown?.seq !== latest.seq) setShown(latest);
  }, [state.items, dismissed, shown]);

  const d = shown?.data ?? {};
  const budget = String(d.budget ?? "");
  const where = WHERE[budget];
  const close = () => {
    if (shown) setDismissed(shown.seq);
    setShown(null);
  };
  return (
    <Dialog open={shown !== null} onOpenChange={(o) => !o && close()}>
      <DialogContent data-testid="budget-dialog">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Wallet className="size-4 text-warning-text" aria-hidden /> {NAME[budget] ? `The ${NAME[budget]} budget is reached` : "Budget reached"}
          </DialogTitle>
          <DialogDescription>
            {d.limit_usd != null ? (
              <>
                Spent {usd(String(d.spent_usd), 4)} of the {usd(String(d.limit_usd))} {NAME[budget] ?? ""} budget, so the agent stopped
                before the next model call.
              </>
            ) : (
              String(d.message ?? "The agent stopped before the next model call.")
            )}
          </DialogDescription>
        </DialogHeader>
        {where && <p className="text-small">{where.text}</p>}
        <DialogFooter>
          {where?.href && (
            <Button variant="outline" asChild>
              <Link href={where.href}>{where.link}</Link>
            </Button>
          )}
          <Button variant="outline" asChild>
            <Link href="/usage">Open Usage</Link>
          </Button>
          <Button onClick={close}>OK</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
