"use client";

import { CheckCircle2, ExternalLink } from "lucide-react";
import { useState, type FormEvent, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { errorMessage } from "@/lib/api/client";
import { useMe, useProject, usePush, useSession, type PushResult } from "@/lib/api/hooks";

/**
 * Push to GitHub (ADR 0020): commits the session's work and pushes its branch to the project's repository, or to any
 * https repository the user names. The token is sent once and not stored; the server's GITHUB_TOKEN is used when the
 * field is empty. On GitHub the result links to the branch and to "open a pull request".
 */
export function PushDialog({ sessionId, open, onOpenChange }: { sessionId: string; open: boolean; onOpenChange: (open: boolean) => void }) {
  const session = useSession(sessionId);
  const projectId = session.data?.project_id ?? "";
  const project = useProject(projectId);
  const me = useMe();
  const push = usePush(sessionId, projectId);
  const [url, setUrl] = useState("");
  const [branch, setBranch] = useState("");
  const [message, setMessage] = useState("");
  const [token, setToken] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<PushResult | null>(null);

  // Fill the form each time it opens.
  const [prevOpen, setPrevOpen] = useState(false);
  if (open !== prevOpen) {
    setPrevOpen(open);
    if (open) {
      setUrl(project.data?.repo_url ?? "");
      setBranch(session.data?.branch ?? "");
      setMessage(session.data?.title ?? "");
      setToken("");
      setError(null);
      setResult(null);
    }
  }

  const hasServerToken = Boolean(me.data?.has_github_token);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    if (!url.trim()) return setError("Enter the repository's https address.");
    try {
      const res = await push.mutateAsync({
        repo_url: url.trim(),
        branch: branch.trim() || null,
        message: message.trim() || null,
        token: token.trim() || null,
      });
      setToken("");
      setResult(res);
    } catch (err) {
      setError(errorMessage(err));
    }
  };

  const field = (id: string, label: string, input: ReactNode, hint?: ReactNode) => (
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
          <DialogTitle>Push to GitHub</DialogTitle>
          <DialogDescription>
            The session&apos;s changes are committed and its branch is pushed. Nothing is merged: open a pull request on GitHub to review it.
          </DialogDescription>
        </DialogHeader>
        {result ? (
          <div className="space-y-4">
            <p role="status" className="flex items-start gap-2 rounded-lg bg-success-soft px-3 py-2 text-small text-success-text">
              <CheckCircle2 className="mt-0.5 size-4 shrink-0" aria-hidden />
              <span>
                Pushed <code className="font-mono">{result.branch}</code> at <code className="font-mono">{result.commit.slice(0, 7)}</code>.
              </span>
            </p>
            <DialogFooter className="gap-2">
              {result.branch_url && (
                <Button variant="outline" asChild>
                  <a href={result.branch_url} target="_blank" rel="noopener noreferrer">
                    <ExternalLink aria-hidden /> View branch
                  </a>
                </Button>
              )}
              {result.pull_request_url ? (
                <Button asChild>
                  <a href={result.pull_request_url} target="_blank" rel="noopener noreferrer">
                    <ExternalLink aria-hidden /> Open pull request
                  </a>
                </Button>
              ) : (
                <Button onClick={() => onOpenChange(false)}>Done</Button>
              )}
            </DialogFooter>
          </div>
        ) : (
          <form onSubmit={submit} className="space-y-4" noValidate>
            {field(
              "push-url",
              "Repository",
              <Input
                id="push-url"
                value={url}
                onChange={(e) => setUrl(e.target.value)}
                placeholder="https://github.com/owner/repo.git"
                autoComplete="off"
                spellCheck={false}
              />,
              project.data?.repo_url ? undefined : "This project was not imported from git. Create an empty repository on GitHub and paste its address.",
            )}
            {field(
              "push-branch",
              "Branch",
              <Input id="push-branch" value={branch} onChange={(e) => setBranch(e.target.value)} autoComplete="off" spellCheck={false} />,
              "A new branch is safest. An existing branch with other commits is refused, never overwritten.",
            )}
            {field("push-message", "Commit message", <Input id="push-message" value={message} onChange={(e) => setMessage(e.target.value)} autoComplete="off" />)}
            {field(
              "push-token",
              hasServerToken ? "Access token (optional)" : "Access token",
              <Input id="push-token" type="password" value={token} onChange={(e) => setToken(e.target.value)} autoComplete="off" />,
              hasServerToken ? (
                "Leave empty to use the server's GITHUB_TOKEN. Used once, not stored."
              ) : (
                <>
                  A GitHub token with <strong className="font-medium">Contents: read and write</strong> on this repository. Used once, not stored.
                </>
              ),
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
              <Button type="submit" disabled={push.isPending}>
                {push.isPending ? "Pushing..." : "Push"}
              </Button>
            </DialogFooter>
          </form>
        )}
      </DialogContent>
    </Dialog>
  );
}
