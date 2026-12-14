"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError, safeNextPath } from "@/lib/api/client";
import { useLogin, useMe } from "@/lib/api/hooks";

import { APP_NAME } from "./sidebar";

/** Sign in (plan 7.4): a centred 400 px card; errors inline. */
export function SignIn() {
  const router = useRouter();
  const params = useSearchParams();
  const login = useLogin();
  const me = useMe();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);

  // Already signed in (another tab, or AUTH_MODE=none): go where the link pointed instead of asking again.
  useEffect(() => {
    if (me.data) router.replace(safeNextPath(params.get("next"), window.location.origin));
  }, [me.data, params, router]);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      await login.mutateAsync({ email: email.trim(), password });
      router.replace(safeNextPath(params.get("next"), window.location.origin));
    } catch (err) {
      if (err instanceof ApiError && err.status === 429) setError("Too many attempts. Wait a minute and try again.");
      else if (err instanceof ApiError && (err.status === 401 || err.status === 422)) setError("Email or password is wrong.");
      else setError("Could not sign in. Check that the server is running.");
    }
  };

  return (
    <main className="flex min-h-dvh items-center justify-center bg-background p-4">
      <form onSubmit={submit} className="w-full max-w-[400px] space-y-5 rounded-2xl border bg-surface p-6" noValidate>
        <div className="space-y-1">
          <div className="mb-3 flex size-9 items-center justify-center rounded-lg bg-brand text-small font-bold text-primary-foreground" aria-hidden>
            {"</>"}
          </div>
          <h1 className="text-title font-semibold">Sign in to {APP_NAME}</h1>
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="email">Email</Label>
          <Input id="email" type="email" autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} required autoFocus />
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="password">Password</Label>
          <Input
            id="password"
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
          />
        </div>
        {error && (
          <p role="alert" className="text-small text-danger-text">
            {error}
          </p>
        )}
        <Button type="submit" className="h-10 w-full" disabled={login.isPending || !email || !password}>
          {login.isPending ? "Signing in..." : "Sign in"}
        </Button>
      </form>
    </main>
  );
}
