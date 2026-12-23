/**
 * Transcript reducer: session events (plan 4.6) -> UI items (plan 7.5). Pure and unit-tested.
 *
 * Items keep the order of their first event; later events update them in place (deltas append to a message, output
 * to a tool call). The server's GET /transcript returns the same shape, so a page load starts from it and live events
 * continue from `lastSeq`.
 */

export type Payload = Record<string, unknown>;

export interface SessionEvent {
  seq: number;
  type: string;
  payload: Payload;
}

export interface MessageItem {
  kind: "message";
  key: string;
  seq: number;
  id: string;
  role: "user" | "assistant";
  text: string;
  streaming: boolean;
  runId?: string | null;
  modelId?: string | null;
  mode?: string | null;
  pending?: boolean;
}

export interface ToolItem {
  kind: "tool";
  key: string;
  seq: number;
  id: string;
  runId: string | null;
  tool: string;
  argsSummary: string;
  status: string;
  output: string;
  truncated: boolean;
  exitCode: number | null;
  summary: string;
  durationMs: number | null;
  source: "agent" | "user";
  files: FileItem[];
}

export interface FileItem {
  kind: "file";
  key: string;
  seq: number;
  path: string;
  change: string;
  additions: number;
  deletions: number;
  callId: string | null;
  diff: string | null;
}

export interface RunItem {
  kind: "run";
  key: string;
  seq: number;
  id: string;
  role: string;
  tier: string;
  modelId: string;
  displayName: string;
  taskId: string | null;
  runKind: string;
  status: "running" | "done";
  outcome: string | null;
  reason: string | null;
  warning: string | null;
}

export interface NoteItem {
  kind: "routing" | "escalation" | "error" | "summary" | "task" | "approval" | "plan" | "verification" | "todo" | "project";
  key: string;
  seq: number;
  id?: string;
  data: Payload;
}

export type Item = MessageItem | ToolItem | FileItem | RunItem | NoteItem;

export interface TranscriptState {
  items: Item[];
  index: Record<string, number>;
  lastSeq: number;
  status: string | null;
  statusReason: string | null;
  cost: { session: string; frontier: string } | null;
  runs: Record<string, RunItem>;
  routing: Record<string, Payload>;
  /** The current step, for the status line ("Running tests..."). */
  activity: string | null;
  /** Task rows from task.status, by task id (progress strip). */
  tasks: Record<string, Payload>;
  /** The latest plan (plan.proposed / plan.decided). */
  plan: Payload | null;
  /** The open verification round per task (one card per round of checks). */
  verifyRound: Record<string, string>;
}

export const emptyTranscript = (): TranscriptState => ({
  items: [],
  index: {},
  lastSeq: 0,
  status: null,
  statusReason: null,
  cost: null,
  runs: {},
  routing: {},
  activity: null,
  tasks: {},
  plan: null,
  verifyRound: {},
});

const str = (v: unknown, d = ""): string => (typeof v === "string" ? v : v == null ? d : String(v));
const num = (v: unknown): number | null => (typeof v === "number" ? v : v == null ? null : Number(v));

const ACTIVITY: Record<string, string> = {
  read_file: "Reading files",
  search: "Searching the code",
  list_dir: "Looking at the project",
  repo_map: "Mapping the project",
  git_diff: "Reviewing the diff",
  str_replace: "Editing files",
  write_file: "Writing files",
  bash: "Running a command",
  run_tests: "Running tests",
  todo_write: "Planning the steps",
  finish: "Finishing up",
};

function put<T extends Item>(s: TranscriptState, item: T): T {
  const at = s.index[item.key];
  if (at === undefined) {
    s.index[item.key] = s.items.length;
    s.items.push(item);
    return item;
  }
  return s.items[at] as T;
}

function toolItem(s: TranscriptState, seq: number, id: string): ToolItem {
  return put<ToolItem>(s, {
    kind: "tool",
    key: `tool:${id}`,
    seq,
    id,
    runId: null,
    tool: "",
    argsSummary: "",
    status: "running",
    output: "",
    truncated: false,
    exitCode: null,
    summary: "",
    durationMs: null,
    source: "agent",
    files: [],
  });
}

const TOOL_OUTPUT_CHARS = 50_000;

/** Apply one event. Returns a new state object (items are copied on write so React sees the change). */
export function applyEvent(prev: TranscriptState, ev: SessionEvent): TranscriptState {
  if (ev.seq <= prev.lastSeq) return prev; // duplicate after a reconnect
  const s: TranscriptState = { ...prev, items: prev.items.slice(), index: { ...prev.index }, lastSeq: ev.seq };
  const p = ev.payload;
  const touch = <T extends Item>(key: string): T | undefined => {
    const at = s.index[key];
    if (at === undefined) return undefined;
    const copy = { ...s.items[at] } as T;
    s.items[at] = copy;
    return copy;
  };

  switch (ev.type) {
    case "message.created": {
      const content = (p.content ?? {}) as Payload;
      const id = str(p.message_id);
      // An optimistic message (pending) is replaced by the confirmed one.
      const pendingAt = s.items.findIndex((i) => i.kind === "message" && i.pending && i.role === "user");
      const item: MessageItem = {
        kind: "message",
        key: `msg:${id}`,
        seq: ev.seq,
        id,
        role: str(p.role) === "assistant" ? "assistant" : "user",
        text: str(content.text),
        streaming: false,
        mode: content.mode ? str(content.mode) : null,
      };
      if (pendingAt >= 0) {
        const old = s.items[pendingAt];
        delete s.index[old.key];
        s.items[pendingAt] = item;
        s.index[item.key] = pendingAt;
      } else {
        put(s, item);
      }
      // The server sets the session running in the same transaction as a user message (it queues the turn), but the
      // worker's session.status comes later: without this a second message looks sendable and gets 409 session_busy.
      if (item.role === "user") {
        s.status = "running";
        s.statusReason = null;
        if (!prev.activity) s.activity = "Starting";
      }
      break;
    }
    case "message.delta": {
      const id = str(p.message_id);
      const existing = touch<MessageItem>(`msg:${id}`);
      const item =
        existing ??
        put<MessageItem>(s, {
          kind: "message",
          key: `msg:${id}`,
          seq: ev.seq,
          id,
          role: "assistant",
          text: "",
          streaming: true,
          runId: str(p.run_id) || null,
        });
      item.text += str(p.text);
      item.streaming = true;
      s.activity = "Writing";
      break;
    }
    case "message.completed": {
      const id = str(p.message_id);
      const item =
        touch<MessageItem>(`msg:${id}`) ??
        put<MessageItem>(s, { kind: "message", key: `msg:${id}`, seq: ev.seq, id, role: "assistant", text: "", streaming: false });
      item.text = str(p.text);
      item.streaming = false;
      item.runId = str(p.run_id) || null;
      item.modelId = str(p.model_id) || null;
      break;
    }
    case "run.started": {
      const run: RunItem = {
        kind: "run",
        key: `run:${str(p.run_id)}`,
        seq: ev.seq,
        id: str(p.run_id),
        role: str(p.role),
        tier: str(p.tier),
        modelId: str(p.model_id),
        displayName: str(p.display_name, str(p.model_id)),
        taskId: p.task_id ? str(p.task_id) : null,
        runKind: str(p.kind, "executor"),
        status: "running",
        outcome: null,
        reason: null,
        warning: p.warning ? str(p.warning) : null,
      };
      put(s, run);
      s.runs = { ...s.runs, [run.id]: run };
      s.activity = "Thinking";
      break;
    }
    case "run.completed": {
      const id = str(p.run_id);
      const run = touch<RunItem>(`run:${id}`);
      if (run) {
        run.status = "done";
        run.outcome = str(p.outcome) || null;
        run.reason = p.reason ? str(p.reason) : null;
        s.runs = { ...s.runs, [id]: run };
      }
      const closed = p.outcome === "interrupted" ? "interrupted" : "cancelled";
      s.items = s.items.map((i) =>
        i.kind === "tool" && i.runId === id && i.status === "running" ? { ...i, status: closed } : i,
      );
      break;
    }
    case "tool.started": {
      const id = str(p.call_id);
      const item = touch<ToolItem>(`tool:${id}`) ?? toolItem(s, ev.seq, id);
      item.runId = p.run_id ? str(p.run_id) : null;
      item.tool = str(p.tool);
      item.argsSummary = str(p.args_summary);
      item.source = p.source === "user" ? "user" : "agent";
      item.status = "running";
      if (item.source === "agent") s.activity = ACTIVITY[item.tool] ?? "Working";
      break;
    }
    case "tool.output": {
      const id = str(p.call_id);
      const item = touch<ToolItem>(`tool:${id}`) ?? toolItem(s, ev.seq, id);
      if (item.output.length < TOOL_OUTPUT_CHARS) {
        item.output = (item.output + str(p.chunk)).slice(0, TOOL_OUTPUT_CHARS);
      } else {
        item.truncated = true;
      }
      break;
    }
    case "tool.completed": {
      const id = str(p.call_id);
      const item = touch<ToolItem>(`tool:${id}`) ?? toolItem(s, ev.seq, id);
      item.status = str(p.status, "ok");
      item.exitCode = num(p.exit_code);
      item.summary = str(p.summary);
      item.durationMs = num(p.duration_ms);
      if (p.tool && !item.tool) item.tool = str(p.tool);
      if (p.source === "user") item.source = "user";
      break;
    }
    case "file.changed": {
      const callId = p.call_id ? str(p.call_id) : null;
      const file: FileItem = {
        kind: "file",
        key: `file:${callId ?? ev.seq}:${str(p.path)}`,
        seq: ev.seq,
        path: str(p.path),
        change: str(p.change, "modified"),
        additions: num(p.additions) ?? 0,
        deletions: num(p.deletions) ?? 0,
        callId,
        diff: p.diff ? str(p.diff) : null,
      };
      const tool = callId ? touch<ToolItem>(`tool:${callId}`) : undefined;
      if (tool) tool.files = [...tool.files, file];
      else put(s, file);
      break;
    }
    case "todo.updated": {
      const key = `todo:${str(p.run_id)}`;
      const item = touch<NoteItem>(key) ?? put<NoteItem>(s, { kind: "todo", key, seq: ev.seq, data: {} });
      item.data = { ...p };
      break;
    }
    case "routing.decision": {
      put<NoteItem>(s, { kind: "routing", key: `routing:${ev.seq}`, seq: ev.seq, data: p });
      if (p.task_id) s.routing = { ...s.routing, [str(p.task_id)]: p };
      break;
    }
    case "escalation":
      put<NoteItem>(s, { kind: "escalation", key: `escalation:${ev.seq}`, seq: ev.seq, data: p });
      break;
    case "approval.requested":
    case "approval.decided": {
      const key = `approval:${str(p.approval_id)}`;
      const item =
        touch<NoteItem>(key) ?? put<NoteItem>(s, { kind: "approval", key, seq: ev.seq, id: str(p.approval_id), data: {} });
      item.data = { ...item.data, ...p, payload: p.payload && Object.keys(p.payload as Payload).length ? p.payload : item.data.payload };
      break;
    }
    case "plan.proposed":
    case "plan.decided": {
      const key = `plan:${str(p.plan_id)}`;
      const item = touch<NoteItem>(key) ?? put<NoteItem>(s, { kind: "plan", key, seq: ev.seq, id: str(p.plan_id), data: {} });
      item.data = { ...item.data, ...p, status: ev.type === "plan.proposed" ? "draft" : p.status };
      s.plan = item.data;
      break;
    }
    case "task.status": {
      const id = str(p.task_id);
      s.tasks = { ...s.tasks, [id]: { ...(s.tasks[id] ?? {}), ...p } };
      if (p.status !== "verifying" && s.verifyRound[id]) {
        const rounds = { ...s.verifyRound };
        delete rounds[id];
        s.verifyRound = rounds;
      }
      if (p.status === "running" && p.title) s.activity = `Working on: ${str(p.title)}`;
      break;
    }
    case "verification.started":
    case "verification.completed": {
      const taskId = str(p.task_id);
      let key = s.verifyRound[taskId];
      if (!key) {
        key = `verify:${taskId}:${ev.seq}`;
        s.verifyRound = { ...s.verifyRound, [taskId]: key };
      }
      const item = touch<NoteItem>(key) ?? put<NoteItem>(s, { kind: "verification", key, seq: ev.seq, id: taskId, data: { stages: [] } });
      const stages = ((item.data.stages as Payload[]) ?? []).slice();
      const at = stages.findIndex((st) => st.stage === p.stage);
      if (at >= 0) stages[at] = { ...stages[at], ...p };
      else stages.push({ ...p });
      item.data = { ...item.data, task_id: taskId, title: s.tasks[taskId]?.title ?? item.data.title, stages };
      if (ev.type === "verification.started") s.activity = `Checking (${str(p.stage)})`;
      else if (p.status === "failed" || p.status === "error") {
        const rounds = { ...s.verifyRound };
        delete rounds[taskId];
        s.verifyRound = rounds;
      }
      break;
    }
    case "cost.updated":
      s.cost = { session: str(p.session_cost_usd, "0"), frontier: str(p.est_frontier_cost_usd, "0") };
      break;
    case "session.status":
      s.status = str(p.status) || null;
      s.statusReason = p.reason ? str(p.reason) : null;
      if (s.status !== "running") s.activity = null;
      else if (!prev.activity) s.activity = "Starting";
      break;
    case "session.summary":
      put<NoteItem>(s, { kind: "summary", key: `summary:${ev.seq}`, seq: ev.seq, data: p });
      if (s.verifyRound[""]) {
        // Checks without a task (/test, /review) end with the turn: the next command gets a card of its own.
        const rounds = { ...s.verifyRound };
        delete rounds[""];
        s.verifyRound = rounds;
      }
      break;
    case "error":
      put<NoteItem>(s, { kind: "error", key: `error:${ev.seq}`, seq: ev.seq, data: p });
      break;
    case "session.project": // ADR 0038: the session moved into a new project of its own
      put<NoteItem>(s, { kind: "project", key: `project:${ev.seq}`, seq: ev.seq, data: p });
      break;
    default:
      break;
  }
  return s;
}

export function applyEvents(state: TranscriptState, events: SessionEvent[]): TranscriptState {
  return events.reduce(applyEvent, state);
}

/** Add an optimistic user message (pending style until `message.created` confirms it). */
export function addPending(state: TranscriptState, text: string, mode: string): TranscriptState {
  const key = `pending:${state.items.length}:${Date.now()}`;
  const item: MessageItem = {
    kind: "message",
    key,
    seq: state.lastSeq + 0.5,
    id: key,
    role: "user",
    text,
    streaming: false,
    mode,
    pending: true,
  };
  return { ...state, items: [...state.items, item], index: { ...state.index, [key]: state.items.length } };
}

export function dropPending(state: TranscriptState): TranscriptState {
  const items = state.items.filter((i) => !(i.kind === "message" && i.pending));
  const index: Record<string, number> = {};
  items.forEach((i, n) => (index[i.key] = n));
  return { ...state, items, index };
}

/** Model id -> display name and tier, from the runs seen so far. */
export function modelNames(state: TranscriptState): Record<string, string> {
  const out: Record<string, string> = {};
  for (const r of Object.values(state.runs)) if (r.modelId) out[r.modelId] = r.displayName || r.modelId;
  return out;
}

export function modelTiers(state: TranscriptState): Record<string, string> {
  const out: Record<string, string> = {};
  for (const r of Object.values(state.runs)) if (r.modelId) out[r.modelId] = r.tier;
  return out;
}

// ------------------------------------------------------------------ display grouping
export const READ_TOOLS = new Set(["read_file", "search", "list_dir", "repo_map", "git_diff"]);
export const EDIT_TOOLS = new Set(["str_replace", "write_file"]);

export type DisplayItem =
  | { kind: "group"; key: string; tools: ToolItem[] }
  | { kind: "edit"; key: string; tool: ToolItem }
  | { kind: "command"; key: string; tool: ToolItem }
  | { kind: "item"; key: string; item: Item };

/**
 * Turn items into what the transcript shows: consecutive read-only calls fold into one "Explored ..." group, edits
 * become edit cards, commands command cards. User terminal commands, runs and todo bookkeeping are not shown inline.
 */
export function toDisplay(items: Item[]): DisplayItem[] {
  const out: DisplayItem[] = [];
  let group: ToolItem[] = [];
  const flush = () => {
    if (group.length) out.push({ kind: "group", key: `group:${group[0].key}`, tools: group });
    group = [];
  };
  for (const item of items) {
    if (item.kind === "tool") {
      // ask_user: the question card shows the question and the answer (ADR 0053).
      if (item.source === "user" || item.tool === "finish" || item.tool === "ask_user") continue;
      if (READ_TOOLS.has(item.tool) || item.tool === "todo_write") {
        group.push(item);
        continue;
      }
      flush();
      if (EDIT_TOOLS.has(item.tool)) out.push({ kind: "edit", key: item.key, tool: item });
      else out.push({ kind: "command", key: item.key, tool: item });
      continue;
    }
    if (item.kind === "run" || (item.kind === "message" && item.role === "assistant" && !item.text.trim())) continue;
    flush();
    out.push({ kind: "item", key: item.key, item });
  }
  flush();
  return out;
}

/** "Explored 6 files and 2 searches" (plan 7.5, tool group). */
export function groupLabel(tools: ToolItem[]): string {
  const reads = tools.filter((t) => t.tool === "read_file").length;
  const searches = tools.filter((t) => t.tool === "search").length;
  const lists = tools.filter((t) => t.tool === "list_dir" || t.tool === "repo_map").length;
  const other = tools.length - reads - searches - lists;
  const parts: string[] = [];
  if (reads) parts.push(`${reads} ${reads === 1 ? "file" : "files"}`);
  if (searches) parts.push(`${searches} ${searches === 1 ? "search" : "searches"}`);
  if (lists) parts.push(`${lists} ${lists === 1 ? "listing" : "listings"}`);
  if (other) parts.push(`${other} ${other === 1 ? "step" : "steps"}`);
  const running = tools.some((t) => t.status === "running");
  const verb = running ? "Exploring" : "Explored";
  if (!parts.length) return verb;
  const last = parts.pop();
  return `${verb} ${parts.length ? parts.join(", ") + " and " : ""}${last}`;
}

/** Commands for the Terminal tab: agent commands and the user's own, in order. */
export function terminalCommands(items: Item[]): ToolItem[] {
  return items.filter((i): i is ToolItem => i.kind === "tool" && (i.tool === "bash" || i.tool === "run_tests"));
}

/** The transcript as markdown (header "..." menu: Export transcript). */
export function toMarkdown(title: string, items: Item[]): string {
  const lines = [`# ${title}`, ""];
  for (const d of toDisplay(items)) {
    if (d.kind === "item" && d.item.kind === "message") {
      lines.push(d.item.role === "user" ? `**You:** ${d.item.text}` : d.item.text, "");
    } else if (d.kind === "group") {
      lines.push(`_${groupLabel(d.tools)}_`, "");
    } else if (d.kind === "edit") {
      for (const f of d.tool.files) lines.push(`- Edited \`${f.path}\` (+${f.additions} -${f.deletions})`);
      lines.push("");
    } else if (d.kind === "command") {
      lines.push("```", `$ ${d.tool.argsSummary}`, d.tool.output.trimEnd().split("\n").slice(-20).join("\n"), "```", "");
    }
  }
  return lines.join("\n");
}
