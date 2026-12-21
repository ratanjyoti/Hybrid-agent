"use client";

import { ArrowUp, FileCode2, Square, Terminal, X } from "lucide-react";
import {
  forwardRef,
  useEffect,
  useId,
  useImperativeHandle,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
} from "react";

import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useFileList, useProjectFileList, type Mode, type Policy } from "@/lib/api/hooks";
import { extractMentions, fuzzyFilter } from "@/lib/fuzzy";
import { cn } from "@/lib/utils";

export interface ComposerSubmit {
  text: string;
  mode: Mode;
  policy: Policy;
  mentions: string[];
}

export interface ComposerHandle {
  focus: () => void;
  setText: (text: string) => void;
}

export const SLASH_COMMANDS: { cmd: string; hint: string; client?: boolean }[] = [
  { cmd: "/build", hint: "Build: make the change" },
  { cmd: "/plan", hint: "Plan first, then build after you approve" },
  { cmd: "/ask", hint: "Ask about the code; no changes" },
  { cmd: "/review", hint: "Review the uncommitted changes" },
  { cmd: "/test", hint: "Run the checks now" },
  { cmd: "/compact", hint: "Summarise the conversation to save tokens" },
  { cmd: "/cost", hint: "Show what this session cost", client: true },
  { cmd: "/undo", hint: "Undo the last task", client: true },
  { cmd: "/clear", hint: "New session on the same project", client: true },
];

const MODES: { value: Mode; label: string }[] = [
  { value: "ask", label: "Ask" },
  { value: "plan", label: "Plan" },
  { value: "build", label: "Build" },
];
const POLICIES: { value: Policy; label: string }[] = [
  { value: "auto", label: "Auto" },
  { value: "frontier_only", label: "Frontier only" },
  { value: "open_only", label: "Open only" },
];

// A compact box (ADR 0046): one line when empty, it grows to 6 lines and then scrolls. 6 x 24 px + 12 px of
// padding is the textarea's max-h-[156px] below.
const MAX_LINES = 6;
const LINE_PX = 24;
const PAD_PX = 12;

/** The server's limit for one message (MessageIn.text, max_length 20,000). */
export const MAX_MESSAGE = 20_000;
/** The length counter shows from here on. */
const COUNT_FROM = 18_000;
const formatCount = (n: number) => n.toLocaleString("en-US");

/** The length the server checks: of the trimmed text, in code points (Python's len), not UTF-16 units. */
function messageLength(text: string): number {
  return text.length < COUNT_FROM ? text.length : Array.from(text.trim()).length;
}

/** The text without the `@path` mention (and the space after it), for removing a mention chip. */
export function withoutMention(text: string, path: string): string {
  const escaped = path.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return text.replace(new RegExp(`(?<=^|\\s)@${escaped}(?:[ \\t]+|(?=[\\s.,;:!?)]|$))`, "g"), "");
}

type Menu = { kind: "slash"; items: typeof SLASH_COMMANDS } | { kind: "file"; items: string[]; start: number } | null;

export const Composer = forwardRef<
  ComposerHandle,
  {
    sessionId?: string;
    /** Without a session (Home), the @ picker lists this project's files at its default branch. */
    projectId?: string;
    mode: Mode;
    policy: Policy;
    onModeChange: (m: Mode) => void;
    onPolicyChange: (p: Policy) => void;
    onSubmit: (v: ComposerSubmit) => void | Promise<unknown>;
    onClientCommand?: (cmd: string) => void;
    running?: boolean;
    onStop?: () => void;
    disabled?: boolean;
    left?: ReactNode;
    right?: ReactNode;
    hint?: ReactNode;
    placeholder?: string;
    autoFocus?: boolean;
    className?: string;
  }
>(function Composer(props, ref) {
  const { sessionId, projectId, mode, policy, running, disabled } = props;
  const [text, setText] = useState("");
  const [menu, setMenu] = useState<Menu>(null);
  const [active, setActive] = useState(0);
  const [sending, setSending] = useState(false);
  const area = useRef<HTMLTextAreaElement>(null);
  // Unique per composer: with cacheComponents a hidden earlier route keeps its composer mounted (ask-chat-06).
  const uid = useId();
  const inputId = `${uid}-input`;
  const menuId = `${uid}-menu`;
  const countId = `${uid}-count`;
  const sessionFiles = useFileList(sessionId ?? "", Boolean(sessionId));
  const projectFiles = useProjectFileList(projectId ?? "", !sessionId && Boolean(projectId));
  const files = sessionId ? sessionFiles : projectFiles;
  const hasFiles = Boolean(sessionId || projectId);
  const fileSet = useMemo(() => new Set(files.data?.files ?? []), [files.data]);
  const mentioned = useMemo(() => extractMentions(text, fileSet), [text, fileSet]);
  const length = messageLength(text);
  const tooLong = length > MAX_MESSAGE;

  // Grow or shrink with the committed text. A layout effect measures after React has applied the value, so a
  // cleared composer is never measured with the old text (ask-chat-02: a frame after an await could run first).
  useLayoutEffect(() => {
    const el = area.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, MAX_LINES * LINE_PX + PAD_PX)}px`;
  }, [text]);

  // autoFocus once the composer is usable (on Home it stays disabled until the projects have loaded).
  const focusedOnce = useRef(false);
  useEffect(() => {
    if (props.autoFocus && !disabled && !focusedOnce.current) {
      focusedOnce.current = true;
      area.current?.focus();
    }
  }, [props.autoFocus, disabled]);

  useImperativeHandle(ref, () => ({
    focus: () => area.current?.focus(),
    setText: (t: string) => {
      setText(t);
      requestAnimationFrame(() => area.current?.focus());
    },
  }));

  const updateMenu = (value: string, caret: number) => {
    const before = value.slice(0, caret);
    if (/^\/\S*$/.test(before)) {
      const items = SLASH_COMMANDS.filter((c) => c.cmd.startsWith(before.toLowerCase()));
      setMenu(items.length ? { kind: "slash", items } : null);
      setActive(0);
      return;
    }
    const at = before.match(/(?:^|\s)@([^\s@]*)$/);
    if (at && hasFiles) {
      const items = fuzzyFilter(at[1], files.data?.files ?? [], 8);
      setMenu({ kind: "file", items, start: caret - at[1].length - 1 });
      setActive(0);
      return;
    }
    setMenu(null);
  };

  const choose = (i: number) => {
    if (!menu) return;
    const el = area.current;
    if (menu.kind === "slash") {
      const c = menu.items[i];
      if (!c) return;
      if (c.client) {
        setText("");
        setMenu(null);
        props.onClientCommand?.(c.cmd);
        return;
      }
      const next = `${c.cmd} `;
      setText(next);
      setMenu(null);
      requestAnimationFrame(() => el?.setSelectionRange(next.length, next.length));
    } else {
      const path = menu.items[i];
      if (!path || !el) return;
      const caret = el.selectionStart;
      const next = `${text.slice(0, menu.start)}@${path} ${text.slice(caret)}`;
      const pos = menu.start + path.length + 2;
      setText(next);
      setMenu(null);
      requestAnimationFrame(() => el.setSelectionRange(pos, pos));
    }
  };

  const canSend = text.trim().length > 0 && !tooLong && !disabled && !sending;

  const removeMention = (path: string) => {
    setText((t) => withoutMention(t, path));
    area.current?.focus();
  };

  const submit = async () => {
    if (!canSend) return;
    const value = text.trim();
    const word = value.split(/\s/, 1)[0].toLowerCase();
    const client = SLASH_COMMANDS.find((c) => c.client && c.cmd === word);
    if (client) {
      setText("");
      props.onClientCommand?.(client.cmd);
      return;
    }
    setSending(true);
    try {
      await props.onSubmit({
        text: value,
        mode,
        policy,
        mentions: extractMentions(value, fileSet),
      });
      setText("");
    } catch {
      // the caller shows the error; keep the text so nothing is lost
    } finally {
      setSending(false);
    }
  };

  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (menu && menu.items.length) {
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        const n = menu.items.length;
        setActive((a) => (a + (e.key === "ArrowDown" ? 1 : n - 1)) % n);
        return;
      }
      if (e.key === "Enter" || e.key === "Tab") {
        e.preventDefault();
        choose(active);
        return;
      }
    }
    if (e.key === "Escape" && menu) {
      e.preventDefault();
      e.stopPropagation();
      setMenu(null);
      return;
    }
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      void submit();
    }
  };

  return (
    <div className={cn("relative", props.className)}>
      {menu && menu.items.length > 0 && (
        <ul
          id={menuId}
          role="listbox"
          aria-label={menu.kind === "slash" ? "Commands" : "Files"}
          className="absolute bottom-full left-0 z-20 mb-2 max-h-72 w-full max-w-md overflow-y-auto rounded-xl border bg-popover p-1 shadow-[var(--shadow-menu)] dark:shadow-none"
        >
          {menu.kind === "slash"
            ? menu.items.map((c, i) => (
                <li
                  key={c.cmd}
                  id={`${menuId}-${i}`}
                  role="option"
                  aria-selected={i === active}
                  onMouseDown={(e) => {
                    e.preventDefault();
                    choose(i);
                  }}
                  onMouseEnter={() => setActive(i)}
                  className={cn("flex cursor-pointer items-center gap-3 rounded-md px-2.5 py-1.5", i === active && "bg-surface-2")}
                >
                  <Terminal className="size-4 text-text-muted" aria-hidden />
                  <span className="font-mono text-code">{c.cmd}</span>
                  <span className="truncate text-small text-text-muted">{c.hint}</span>
                </li>
              ))
            : menu.items.map((p, i) => (
                <li
                  key={p}
                  id={`${menuId}-${i}`}
                  role="option"
                  aria-selected={i === active}
                  onMouseDown={(e) => {
                    e.preventDefault();
                    choose(i);
                  }}
                  onMouseEnter={() => setActive(i)}
                  className={cn("flex cursor-pointer items-center gap-2 rounded-md px-2.5 py-1.5", i === active && "bg-surface-2")}
                >
                  <FileCode2 className="size-4 shrink-0 text-text-muted" aria-hidden />
                  <span className="truncate font-mono text-code">{p}</span>
                </li>
              ))}
        </ul>
      )}
      <div
        className={cn(
          "rounded-2xl border bg-surface p-1.5 shadow-[0_1px_2px_rgb(0_0_0/0.04)] transition-colors focus-within:border-brand-border dark:shadow-none",
          disabled && "opacity-70",
        )}
      >
        {mentioned.length > 0 && (
          // The @path mentions the message will send, as chips (plan 7.5); the text keeps the @path itself.
          <ul aria-label="Mentioned files" className="flex flex-wrap gap-1.5 px-1 pt-0.5 pb-1">
            {mentioned.map((p) => (
              <li
                key={p}
                className="inline-flex h-7 max-w-full min-w-0 items-center gap-1 rounded-full bg-brand-soft pr-0.5 pl-2.5 text-brand-text"
              >
                <FileCode2 className="size-3.5 shrink-0" aria-hidden />
                <span className="truncate font-mono text-caption" title={p}>
                  @{p}
                </span>
                <button
                  type="button"
                  onClick={() => removeMention(p)}
                  disabled={disabled}
                  aria-label={`Remove @${p}`}
                  title="Remove"
                  className="relative flex size-6 shrink-0 items-center justify-center rounded-full transition-colors after:absolute after:-inset-2 after:content-[''] hover:bg-brand/15"
                >
                  <X className="size-3.5" aria-hidden />
                </button>
              </li>
            ))}
          </ul>
        )}
        <label htmlFor={inputId} className="sr-only">
          Message
        </label>
        <textarea
          id={inputId}
          data-composer=""
          ref={area}
          value={text}
          rows={1}
          disabled={disabled}
          placeholder={props.placeholder ?? "Ask, plan or build... (/ for commands, @ for files)"}
          aria-controls={menu ? menuId : undefined}
          aria-autocomplete="list"
          aria-activedescendant={menu && menu.items.length ? `${menuId}-${active}` : undefined}
          aria-describedby={length >= COUNT_FROM ? countId : undefined}
          aria-invalid={tooLong || undefined}
          onChange={(e) => {
            setText(e.target.value);
            updateMenu(e.target.value, e.target.selectionStart);
          }}
          onKeyDown={onKeyDown}
          onBlur={() => setTimeout(() => setMenu(null), 100)}
          className="block max-h-[156px] min-h-9 w-full resize-none bg-transparent px-2 py-1.5 text-reading placeholder:text-text-muted focus:outline-none focus-visible:outline-none"
        />
        <div className="flex flex-wrap items-center gap-1.5 pt-1">
          {props.left}
          <Select value={mode} onValueChange={(v) => props.onModeChange(v as Mode)}>
            <SelectTrigger className="h-8 w-auto gap-1.5 border-none bg-surface-2 text-small shadow-none" aria-label="Mode">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {MODES.map((m) => (
                <SelectItem key={m.value} value={m.value}>
                  {m.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Select value={policy} onValueChange={(v) => props.onPolicyChange(v as Policy)}>
            <SelectTrigger className="h-8 w-auto gap-1.5 border-none bg-surface-2 text-small shadow-none" aria-label="Model policy">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {POLICIES.map((p) => (
                <SelectItem key={p.value} value={p.value}>
                  {p.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <div className="flex-1" />
          {props.right}
          {length >= COUNT_FROM && (
            <span className={cn("px-1 text-caption tabular-nums", tooLong ? "font-medium text-danger-text" : "text-text-muted")}>
              <span aria-hidden>
                {formatCount(length)} / {formatCount(MAX_MESSAGE)}
                {tooLong && " · too long"}
              </span>
              <span id={countId} className="sr-only">
                {`${formatCount(length)} of ${formatCount(MAX_MESSAGE)} characters${tooLong ? ": too long to send" : ""}`}
              </span>
            </span>
          )}
          {running && !text.trim() ? (
            <button
              type="button"
              onClick={props.onStop}
              aria-label="Stop the agent (Esc)"
              title="Stop (Esc)"
              className="flex size-10 items-center justify-center rounded-full bg-text text-background sm:size-9 transition-opacity hover:opacity-85"
            >
              <Square className="size-3.5 fill-current" aria-hidden />
            </button>
          ) : (
            <button
              type="button"
              onClick={() => void submit()}
              disabled={!canSend}
              aria-label={running ? "Queue the message" : "Send"}
              title={
                tooLong
                  ? `A message can have at most ${formatCount(MAX_MESSAGE)} characters`
                  : running
                    ? "Queue: sent when the agent finishes"
                    : "Send (Enter)"
              }
              className="flex size-10 items-center justify-center rounded-full bg-brand text-primary-foreground sm:size-9 transition-colors hover:bg-brand-hover disabled:cursor-not-allowed disabled:bg-surface-3 disabled:text-text-muted"
            >
              <ArrowUp className="size-[18px]" aria-hidden />
            </button>
          )}
        </div>
      </div>
      {props.hint && <div className="px-3 pt-1.5 text-caption text-text-muted">{props.hint}</div>}
    </div>
  );
});
