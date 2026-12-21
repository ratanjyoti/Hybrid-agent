"use client";

import { Wallet } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { useIsAdmin } from "@/lib/api/hooks";
import { usd } from "@/lib/format";
import type { NoteItem, TranscriptState } from "@/lib/transcript/reducer";

const NAME: Record<string, string> = { run: "run", task: "task", session: "session", month: "monthly", user: "monthly" };
const WHERE: Record<string, { text: string; href?: string; link?: string }> = {
  run: { text: "Raise the run budget on the Models page (Routing, Run budgets).", href: "/models", link: "Open Models" },
  task: { text: "Raise TASK_BUDGET_USD in .env, then restart the stack (scripts/dev.sh up)." },
  session: { text: "Raise SESSION_BUDGET_USD in .env and restart the stack, or start a new session." },
  month: { text: "Raise MONTHLY_BUDGET_USD in .env and restart the stack, or wait for next month." },
};
/** The same for people who signed up (ADR 0047): they cannot change the server's settings. */
const VISITOR_WHERE: typeof WHERE = {
  run: { text: "Send the message again, or ask for a smaller part of the work." },
  task: { text: "Ask for a smaller part of the work." },
  session: { text: "Start a new session to go on." },
  user: { text: "This is your account's limit. It starts again next month." },
  month: { text: "This is the limit for the whole site. It starts again next month." },
};

/**
 * Budget reached (plan 7.7): a dialog naming the budget, the spend and where to raise it. It opens for a
 * `budget_reached` error that arrives while the page is open, not for old ones replayed from history: `since` is the
 * session's last seq when the page opened (useSessionEvents' `replayEnd`; null until known, and nothing opens).
 */
export function BudgetDialog({ state, since }: { state: TranscriptState; since: number | null }) {
  const [dismissed, setDismissed] = useState(0);
  const isAdmin = useIsAdmin();
  const latest = [...state.items]
    .reverse()
    .find((i): i is NoteItem => i.kind === "error" && (i as NoteItem).data.code === "budget_reached");
  // The newest budget error that arrived after the page opened, until it is dismissed.
  const shown = since !== null && latest && latest.seq > since && latest.seq > dismissed ? latest : null;

  const d = shown?.data ?? {};
  const budget = String(d.budget ?? "");
  const where = (isAdmin ? WHERE : VISITOR_WHERE)[budget];
  const close = () => {
    if (shown) setDismissed(shown.seq);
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
