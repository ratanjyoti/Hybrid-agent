"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError, errorMessage, safeNextPath } from "@/lib/api/client";
import { useLogin, useMe, useServiceStatus, useSignUp } from "@/lib/api/hooks";

import { APP_NAME } from "./sidebar";

export const MIN_PASSWORD = 10;

function signInError(err: unknown): string {
  if (err instanceof ApiError && err.status === 429) return "Too many attempts. Wait a minute and try again.";
  if (err instanceof ApiError && (err.status === 401 || err.status === 422)) return "Email or password is wrong.";
  return "Could not sign in. Check that the server is running.";
}

/** Sign in and sign up (plan 7.4, ADR 0047): a centred 400 px card; errors inline. */
export function SignIn({ signUp = false }: { signUp?: boolean }) {
  const router = useRouter();
  const params = useSearchParams();
  const login = useLogin();
  const create = useSignUp();
  const me = useMe();
  const status = useServiceStatus();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const next = params.get("next");
  const suffix = next ? `?next=${encodeURIComponent(next)}` : "";
  const busy = login.isPending || create.isPending;
  const canSignUp = status.data?.signup_enabled ?? false;
  const closed = signUp && status.isSuccess && !canSignUp;
  // Google's terms for its free Gemini service: people must know how it uses their data, and where it is not offered.
  const freeGemini = signUp && (status.data?.gemini_free_tier ?? false);
  const claude = status.data?.claude_models ?? false; // some steps go to Anthropic (ADR 0054)
  const keptDays = status.data?.files_kept_days ?? 0;

  // Already signed in (another tab, or AUTH_MODE=none): go where the link pointed instead of asking again.
  useEffect(() => {
    if (me.data) router.replace(safeNextPath(next, window.location.origin));
  }, [me.data, next, router]);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    if (signUp && password.length < MIN_PASSWORD) {
      setError(`Use a password of at least ${MIN_PASSWORD} characters.`);
      return;
    }
    if (freeGemini && !confirmed) {
      setError("Tick the box to confirm before you create an account.");
      return;
    }
    try {
      const account = { email: email.trim(), password };
      await (signUp ? create.mutateAsync({ ...account, confirmed }) : login.mutateAsync(account));
      router.replace(safeNextPath(next, window.location.origin));
    } catch (err) {
      // Sign-up errors come from the server in plain words (email taken, no more accounts, too many attempts).
      setError(signUp ? errorMessage(err) : signInError(err));
    }
  };

  const linkClass = "font-medium text-brand-text underline underline-offset-2";
  return (
    <main className="flex min-h-dvh items-center justify-center bg-background p-4">
      <form onSubmit={submit} className="w-full max-w-[400px] space-y-5 rounded-2xl border bg-surface p-6" noValidate>
        <div className="space-y-1">
          <div className="mb-3 flex size-9 items-center justify-center rounded-lg bg-brand text-small font-bold text-primary-foreground" aria-hidden>
            {"</>"}
          </div>
          <h1 className="text-title font-semibold">{signUp ? "Create your account" : `Sign in to ${APP_NAME}`}</h1>
          {signUp && !closed && (
            <p className="text-small text-text-muted">
              Your projects and sessions are private to your account. The owner of this site can see them on the server.
              {keptDays > 0 && ` Files that you do not use for ${keptDays} days can be deleted, so keep a copy of your work.`}
            </p>
          )}
        </div>
        {closed ? (
          <p className="text-body text-text-muted">New accounts are not open on this site.</p>
        ) : (
          <>
            <div className="space-y-1.5">
              <Label htmlFor="email">Email</Label>
              <Input id="email" type="email" autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} required autoFocus />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="password">Password</Label>
              <Input
                id="password"
                type="password"
                autoComplete={signUp ? "new-password" : "current-password"}
                aria-describedby={signUp ? "password-help" : undefined}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                required
              />
              {signUp && (
                <p id="password-help" className="text-caption text-text-muted">
                  At least {MIN_PASSWORD} characters. Keep it safe: it cannot be reset by email.
                </p>
              )}
            </div>
            {freeGemini && (
              <div className="space-y-3 rounded-lg border bg-surface-2 p-3 text-small">
                <p id="gemini-note">
                  The agent runs on Google&apos;s free Gemini service. Google may use your messages and code to improve
                  its products, and people may read them. Do not send anything private or confidential.
                  {claude && " Some steps, such as plans and reviews, go to Anthropic's Claude API instead."}
                </p>
                <div className="flex items-start gap-2">
                  <Checkbox
                    id="confirmed"
                    checked={confirmed}
                    onCheckedChange={(v) => setConfirmed(v === true)}
                    aria-describedby="gemini-note"
                    className="mt-0.5"
                  />
                  <Label htmlFor="confirmed" className="font-normal leading-normal">
                    I understand. I am 18 or older, and I am not in the EU, the EEA, Switzerland or the UK, where this
                    free service is not offered.
                  </Label>
                </div>
              </div>
            )}
            {error && (
              <p role="alert" className="text-small text-danger-text">
                {error}
              </p>
            )}
            <Button type="submit" className="h-10 w-full" disabled={busy || !email || !password}>
              {signUp ? (busy ? "Creating..." : "Create account") : busy ? "Signing in..." : "Sign in"}
            </Button>
          </>
        )}
        {signUp ? (
          <p className="text-center text-small text-text-muted">
            {!closed && "Have an account? "}
            <Link href={`/sign-in${suffix}`} className={linkClass}>
              Sign in
            </Link>
          </p>
        ) : (
          canSignUp && (
            <p className="text-center text-small text-text-muted">
              New here?{" "}
              <Link href={`/sign-up${suffix}`} className={linkClass}>
                Create an account
              </Link>
            </p>
          )
        )}
      </form>
    </main>
  );
}
