"use client";

import { AlertTriangle, CheckCircle2, CircleDashed, FileKey2, KeyRound } from "lucide-react";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { errorMessage } from "@/lib/api/client";
import { useProviderKeys, useSetProviderKey, type ProviderKey } from "@/lib/api/hooks";

/**
 * Provider API keys (ADR 0021). A key typed here is stored encrypted on the server and wins over `.env`; the page only
 * ever shows its last four characters.
 */
export function ProviderKeys() {
  const list = useProviderKeys();
  if (list.isPending) {
    return (
      <div className="space-y-2" aria-busy>
        {[0, 1, 2].map((i) => (
          <Skeleton key={i} className="h-12 w-full rounded-lg" />
        ))}
      </div>
    );
  }
  if (list.isError) return <p className="text-small text-danger-text">{errorMessage(list.error)}</p>;
  return (
    <ul className="divide-y overflow-hidden rounded-xl border bg-surface">
      {list.data.items.map((k) => (
        <KeyRow key={k.name} k={k} />
      ))}
    </ul>
  );
}

function Status({ k }: { k: ProviderKey }) {
  if (k.source === "app")
    return (
      <span className="flex items-center gap-1.5 text-caption text-success-text">
        <CheckCircle2 className="size-3.5" aria-hidden /> Saved here{k.last4 && <span className="font-mono">··· {k.last4}</span>}
      </span>
    );
  if (k.source === "env")
    return (
      <span className="flex items-center gap-1.5 text-caption text-text-muted">
        <FileKey2 className="size-3.5" aria-hidden /> From .env{k.last4 && <span className="font-mono">··· {k.last4}</span>}
      </span>
    );
  if (k.source === "unreadable")
    return (
      <span className="flex items-center gap-1.5 text-caption text-warning-text">
        <AlertTriangle className="size-3.5" aria-hidden /> Cannot be read (the server secret changed). Save it again.
      </span>
    );
  return (
    <span className="flex items-center gap-1.5 text-caption text-text-muted">
      <CircleDashed className="size-3.5" aria-hidden /> Not set
    </span>
  );
}

function KeyRow({ k }: { k: ProviderKey }) {
  const set = useSetProviderKey();
  const [editing, setEditing] = useState(false);
  const [confirmRemove, setConfirmRemove] = useState(false);
  const [value, setValue] = useState("");
  const [error, setError] = useState<string | null>(null);
  const inputId = `key-${k.name}`;

  const save = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    const v = value.trim();
    if (v.length < 8) return setError("Paste the whole key.");
    try {
      await set.mutateAsync({ name: k.name, value: v });
      setValue("");
      setEditing(false);
      toast.success(`${k.label} key saved`);
    } catch (err) {
      setError(errorMessage(err));
    }
  };

  const remove = async () => {
    try {
      await set.mutateAsync({ name: k.name, value: null });
      setConfirmRemove(false);
      toast.success(`${k.label} key removed`);
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };

  return (
    <li className="px-4 py-3">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <KeyRound className="size-4 shrink-0 text-text-muted" aria-hidden />
        <div className="min-w-0 flex-1">
          <p className="text-small font-medium">{k.label}</p>
          <Status k={k} />
        </div>
        {!editing && !confirmRemove && (
          <div className="flex gap-2">
            {k.source === "app" && (
              <Button variant="ghost" size="sm" onClick={() => setConfirmRemove(true)}>
                Remove
              </Button>
            )}
            <Button variant="outline" size="sm" onClick={() => setEditing(true)} aria-label={k.source ? `Replace ${k.label} key` : `Add key for ${k.label}`}>
              {k.source ? "Replace" : "Add key"}
            </Button>
          </div>
        )}
        {confirmRemove && (
          <div className="flex items-center gap-2 text-small">
            <span className="text-text-muted">Remove this key?</span>
            <Button variant="ghost" size="sm" onClick={() => setConfirmRemove(false)}>
              Keep
            </Button>
            <Button variant="destructive" size="sm" onClick={remove} disabled={set.isPending}>
              Remove
            </Button>
          </div>
        )}
      </div>
      {editing && (
        <form onSubmit={save} className="mt-3 space-y-2" noValidate>
          <label htmlFor={inputId} className="sr-only">
            {k.label} API key
          </label>
          <div className="flex flex-wrap gap-2">
            <Input
              id={inputId}
              type="password"
              value={value}
              onChange={(e) => setValue(e.target.value)}
              placeholder="Paste the API key"
              autoComplete="off"
              spellCheck={false}
              autoFocus
              className="min-w-0 basis-full font-mono text-small min-[520px]:basis-0 min-[520px]:flex-1"
            />
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="ml-auto h-9 min-[520px]:ml-0"
              onClick={() => {
                setEditing(false);
                setValue("");
                setError(null);
              }}
            >
              Cancel
            </Button>
            <Button type="submit" size="sm" className="h-9" disabled={set.isPending}>
              {set.isPending ? "Saving..." : "Save"}
            </Button>
          </div>
          {error && (
            <p role="alert" className="text-caption text-danger-text">
              {error}
            </p>
          )}
          <p className="text-caption text-text-muted">
            Stored encrypted on the server and used instead of <code className="font-mono">.env</code>. It is never shown again.
          </p>
        </form>
      )}
    </li>
  );
}
