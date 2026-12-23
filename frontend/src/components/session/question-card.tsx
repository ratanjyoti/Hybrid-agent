"use client";

import { MessageCircleQuestionMark } from "lucide-react";
import { useState, type KeyboardEvent } from "react";

import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { errorMessage } from "@/lib/api/client";
import { useDecideApproval } from "@/lib/api/hooks";
import type { NoteItem, Payload } from "@/lib/transcript/reducer";
import { cn } from "@/lib/utils";

/** What "Let the agent decide" sends for a question asked before the work (ADR 0053). */
export const DECIDE_YOURSELF = "Decide yourself, and tell me what you assumed.";

/**
 * The agent's question (ADR 0053).
 * - Asked before any work (kind `clarify`): the answer is your next message, sent from here or from the message box.
 * - Asked by the coding model during the work (kind `question`): the answer goes to the waiting run.
 */
export function QuestionCard({ note, onAnswer }: { note: NoteItem; onAnswer?: (text: string) => Promise<void> }) {
  const decide = useDecideApproval();
  const [text, setText] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const d = note.data;
  const payload = (d.payload ?? {}) as Payload;
  const before = d.kind === "clarify";
  const status = String(d.status ?? "pending");
  const pending = status === "pending";
  const questions = before
    ? ((payload.questions as string[] | undefined) ?? []).map(String)
    : [String(payload.question ?? "")].filter(Boolean);
  const answer = typeof payload.answer === "string" ? payload.answer : "";
  const busy = sending || decide.isPending;
  const ready = !before || Boolean(onAnswer);

  /** `null`: let the agent decide. */
  const send = async (value: string | null) => {
    setError(null);
    setSending(true);
    try {
      if (before) await onAnswer?.(value ?? DECIDE_YOURSELF);
      else if (value === null) await decide.mutateAsync({ id: note.id!, decision: "deny", scope: "once" });
      else await decide.mutateAsync({ id: note.id!, decision: "allow", scope: "once", answer: value });
      setText("");
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setSending(false);
    }
  };
  const submit = () => {
    const value = text.trim();
    if (value) void send(value);
  };
  const onKey = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      submit();
    }
  };

  const title = before
    ? `The agent has ${questions.length > 1 ? "questions" : "a question"} before it starts`
    : "The agent has a question";
  const decided =
    status === "allowed"
      ? answer
        ? `You answered: ${answer}`
        : "Answered."
      : status === "denied"
        ? "Left to the agent."
        : status === "expired"
          ? before
            ? "Withdrawn: the session was stopped."
            : "Expired (the agent stopped)."
          : status;

  return (
    <div
      role="group"
      aria-label={title}
      className={cn(
        "space-y-2 rounded-xl border px-4 py-3 text-small",
        pending ? "border-info/40 bg-info-soft" : "bg-surface text-text-muted",
      )}
      data-testid="question-card"
      data-question-kind={before ? "clarify" : "question"}
    >
      <p className="flex items-start gap-2 font-medium">
        <MessageCircleQuestionMark className={cn("mt-0.5 size-4 shrink-0", pending && "text-info-text")} aria-hidden />
        <span>{title}</span>
      </p>
      {before && pending && typeof payload.summary === "string" && payload.summary && (
        <p className="text-text-muted">What it understood so far: {payload.summary}</p>
      )}
      {questions.length === 1 ? (
        <p>{questions[0]}</p>
      ) : (
        <ol className="list-decimal space-y-1 pl-5">
          {questions.map((q, i) => (
            <li key={i}>{q}</li>
          ))}
        </ol>
      )}
      {pending ? (
        <>
          <Textarea
            aria-label="Your answer"
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={onKey}
            disabled={busy || !ready}
            rows={2}
            maxLength={4000}
            placeholder={before ? "Answer, or change the request" : "Your answer"}
            className="bg-surface"
            data-approval-focus=""
          />
          <div className="flex flex-wrap items-center gap-2">
            <Button size="sm" onClick={submit} disabled={busy || !ready || !text.trim()}>
              Send answer
            </Button>
            <Button size="sm" variant="outline" onClick={() => void send(null)} disabled={busy || !ready}>
              Let the agent decide
            </Button>
            <span className="text-caption text-text-muted">
              {before ? "You can also reply in the message box." : "Ctrl+Enter sends."}
            </span>
          </div>
        </>
      ) : (
        <p>{decided}</p>
      )}
      {error && <p className="text-danger-text">{error}</p>}
    </div>
  );
}
