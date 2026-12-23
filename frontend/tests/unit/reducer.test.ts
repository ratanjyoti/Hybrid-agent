import { describe, expect, it } from "vitest";

import {
  addPending,
  applyEvent,
  applyEvents,
  emptyTranscript,
  groupLabel,
  modelNames,
  type NoteItem,
  terminalCommands,
  toDisplay,
  toMarkdown,
  type MessageItem,
  type SessionEvent,
  type ToolItem,
} from "@/lib/transcript/reducer";

let seq = 0;
const ev = (type: string, payload: Record<string, unknown>): SessionEvent => ({ seq: ++seq, type, payload });

function quickEditEvents(): SessionEvent[] {
  seq = 0;
  return [
    ev("message.created", { message_id: "u1", role: "user", content: { text: "add a hello endpoint", mode: "build" } }),
    ev("session.status", { status: "running" }),
    ev("run.started", { run_id: "r1", role: "open_executor", tier: "open", model_id: "fake-open", display_name: "Fake open" }),
    ev("message.delta", { message_id: "a1", run_id: "r1", text: "I'll look " }),
    ev("message.delta", { message_id: "a1", run_id: "r1", text: "at the app." }),
    ev("message.completed", { message_id: "a1", run_id: "r1", text: "I'll look at the app.", model_id: "fake-open" }),
    ev("tool.started", { call_id: "c1", run_id: "r1", tool: "list_dir", args_summary: "." }),
    ev("tool.completed", { call_id: "c1", status: "ok", summary: "8 entries", duration_ms: 12 }),
    ev("tool.started", { call_id: "c2", run_id: "r1", tool: "search", args_summary: "@app.get" }),
    ev("tool.completed", { call_id: "c2", status: "ok", summary: "1 match" }),
    ev("tool.started", { call_id: "c3", run_id: "r1", tool: "read_file", args_summary: "app/main.py" }),
    ev("tool.completed", { call_id: "c3", status: "ok", summary: "10 lines" }),
    ev("tool.started", { call_id: "c4", run_id: "r1", tool: "str_replace", args_summary: "app/main.py" }),
    ev("file.changed", {
      call_id: "c4",
      path: "app/main.py",
      change: "modified",
      additions: 5,
      deletions: 0,
      diff: "@@ -8,3 +8,8 @@\n+@app.get('/hello')",
    }),
    ev("tool.completed", { call_id: "c4", status: "ok", summary: "+5 -0" }),
    ev("tool.started", { call_id: "c5", run_id: "r1", tool: "bash", args_summary: "python -m py_compile app/main.py" }),
    ev("tool.output", { call_id: "c5", chunk: "app/main.py compiles\n" }),
    ev("tool.completed", { call_id: "c5", status: "ok", exit_code: 0, duration_ms: 300 }),
    ev("run.completed", { run_id: "r1", outcome: "done" }),
    ev("session.summary", { files: 1, cost_usd: "0" }),
    ev("session.status", { status: "idle" }),
  ];
}

describe("applyEvent", () => {
  it("builds messages from deltas and completes them", () => {
    seq = 0;
    let s = applyEvent(emptyTranscript(), ev("message.delta", { message_id: "a", text: "Hel" }));
    s = applyEvent(s, ev("message.delta", { message_id: "a", text: "lo" }));
    expect((s.items[0] as MessageItem).text).toBe("Hello");
    expect((s.items[0] as MessageItem).streaming).toBe(true);
    s = applyEvent(s, ev("message.completed", { message_id: "a", text: "Hello!", model_id: "m" }));
    expect(s.items).toHaveLength(1);
    expect(s.items[0]).toMatchObject({ text: "Hello!", streaming: false, modelId: "m" });
  });

  it("ignores events it has already seen (reconnect replay)", () => {
    const events = quickEditEvents();
    const once = applyEvents(emptyTranscript(), events);
    const twice = applyEvents(once, events);
    expect(twice).toBe(once);
  });

  it("does not mutate the previous state", () => {
    seq = 0;
    const a = applyEvent(emptyTranscript(), ev("message.delta", { message_id: "a", text: "x" }));
    const b = applyEvent(a, ev("message.delta", { message_id: "a", text: "y" }));
    expect((a.items[0] as MessageItem).text).toBe("x");
    expect((b.items[0] as MessageItem).text).toBe("xy");
  });

  it("attaches file changes to their tool call, with the diff head", () => {
    const s = applyEvents(emptyTranscript(), quickEditEvents());
    const edit = s.items.find((i) => i.kind === "tool" && i.tool === "str_replace") as ToolItem;
    expect(edit.files).toHaveLength(1);
    expect(edit.files[0]).toMatchObject({ path: "app/main.py", additions: 5, deletions: 0 });
    expect(edit.files[0].diff).toContain("/hello");
    expect(s.items.some((i) => i.kind === "file")).toBe(false);
  });

  it("collects command output and exit code", () => {
    const s = applyEvents(emptyTranscript(), quickEditEvents());
    const cmd = s.items.find((i) => i.kind === "tool" && i.tool === "bash") as ToolItem;
    expect(cmd).toMatchObject({ status: "ok", exitCode: 0, output: "app/main.py compiles\n", durationMs: 300 });
  });

  it("tracks status, activity and cost", () => {
    seq = 0;
    let s = applyEvent(emptyTranscript(), ev("session.status", { status: "running" }));
    expect(s.activity).toBe("Starting");
    s = applyEvent(s, ev("tool.started", { call_id: "t", run_id: "r", tool: "run_tests", args_summary: "" }));
    expect(s.activity).toBe("Running tests");
    s = applyEvent(s, ev("cost.updated", { session_cost_usd: "0.42", est_frontier_cost_usd: "1.10" }));
    expect(s.cost).toEqual({ session: "0.42", frontier: "1.10" });
    s = applyEvent(s, ev("session.status", { status: "idle" }));
    expect(s.activity).toBeNull();
    expect(s.status).toBe("idle");
  });

  it("closes tool calls left open by an interrupted run", () => {
    seq = 0;
    let s = applyEvent(emptyTranscript(), ev("tool.started", { call_id: "t", run_id: "r", tool: "bash", args_summary: "sleep 9" }));
    s = applyEvent(s, ev("run.completed", { run_id: "r", outcome: "interrupted" }));
    expect((s.items[0] as ToolItem).status).toBe("interrupted");
  });

  it("marks user terminal commands", () => {
    seq = 0;
    const s = applyEvent(
      emptyTranscript(),
      ev("tool.started", { call_id: "u", run_id: null, tool: "bash", args_summary: "ls", source: "user" }),
    );
    expect((s.items[0] as ToolItem).source).toBe("user");
    expect(s.activity).toBeNull();
  });

  it("caps tool output", () => {
    seq = 0;
    let s = applyEvent(emptyTranscript(), ev("tool.started", { call_id: "t", tool: "bash", args_summary: "yes" }));
    for (let n = 0; n < 6; n++) s = applyEvent(s, ev("tool.output", { call_id: "t", chunk: "x".repeat(10_000) }));
    const t = s.items[0] as ToolItem;
    expect(t.output.length).toBe(50_000);
    expect(t.truncated).toBe(true);
  });

  it("merges approval requested and decided", () => {
    seq = 0;
    let s = applyEvent(
      emptyTranscript(),
      ev("approval.requested", { approval_id: "ap", kind: "command", payload: { command: "git push" }, status: "pending" }),
    );
    s = applyEvent(s, ev("approval.decided", { approval_id: "ap", status: "allowed", payload: {} }));
    expect(s.items).toHaveLength(1);
    expect(s.items[0]).toMatchObject({ kind: "approval", data: { status: "allowed", payload: { command: "git push" } } });
  });

  it("replaces the optimistic user message with the confirmed one", () => {
    seq = 0;
    let s = addPending(emptyTranscript(), "hi", "build");
    expect(s.items[0]).toMatchObject({ pending: true, text: "hi" });
    s = applyEvent(s, ev("message.created", { message_id: "m1", role: "user", content: { text: "hi" } }));
    expect(s.items).toHaveLength(1);
    expect(s.items[0]).toMatchObject({ id: "m1" });
    expect((s.items[0] as MessageItem).pending).toBeFalsy();
    expect(s.index["msg:m1"]).toBe(0);
  });

  it("treats a confirmed user message as the start of a turn (the server set the session running)", () => {
    seq = 0;
    let s = applyEvent(emptyTranscript(), ev("session.status", { status: "failed", reason: "budget" }));
    s = applyEvent(s, ev("message.created", { message_id: "m2", role: "user", content: { text: "again" } }));
    expect(s.status).toBe("running");
    expect(s.statusReason).toBeNull();
    expect(s.activity).toBe("Starting");
    // The worker's own status events still win, in order.
    s = applyEvent(s, ev("session.status", { status: "idle" }));
    expect(s.status).toBe("idle");
    // Replaying a finished turn ends idle, not running.
    expect(applyEvents(emptyTranscript(), quickEditEvents()).status).toBe("idle");
  });

  it("does not change the status for an assistant message", () => {
    seq = 0;
    let s = applyEvent(emptyTranscript(), ev("session.status", { status: "idle" }));
    s = applyEvent(s, ev("message.created", { message_id: "a9", role: "assistant", content: { text: "hi" } }));
    expect(s.status).toBe("idle");
  });
});

describe("plans, tasks and checks (M7)", () => {
  it("keeps one plan card and updates it when the plan is decided", () => {
    seq = 0;
    const st = applyEvents(emptyTranscript(), [
      ev("plan.proposed", { plan_id: "p1", title: "Greeter", tasks: [{ id: "t1" }, { id: "t2" }] }),
      ev("plan.decided", { plan_id: "p1", status: "approved" }),
    ]);
    const plans = st.items.filter((i) => i.kind === "plan") as NoteItem[];
    expect(plans).toHaveLength(1);
    expect(plans[0].data.status).toBe("approved");
    expect(plans[0].data.title).toBe("Greeter");
    expect(st.plan?.plan_id).toBe("p1");
  });

  it("tracks task status without adding transcript items", () => {
    seq = 0;
    const st = applyEvents(emptyTranscript(), [
      ev("task.status", { task_id: "a", seq: 1, title: "Fix add", status: "running", plan_id: "p1" }),
      ev("task.status", { task_id: "a", status: "passed" }),
    ]);
    expect(st.items).toHaveLength(0);
    expect(st.tasks.a).toMatchObject({ title: "Fix add", status: "passed", plan_id: "p1" });
  });

  it("groups check stages into one card per round of checks", () => {
    seq = 0;
    const st = applyEvents(emptyTranscript(), [
      ev("task.status", { task_id: "a", title: "Fix add", status: "verifying" }),
      ev("verification.started", { task_id: "a", stage: "test" }),
      ev("verification.completed", { task_id: "a", stage: "test", status: "failed" }),
      ev("task.status", { task_id: "a", status: "running" }),
      ev("task.status", { task_id: "a", status: "verifying" }),
      ev("verification.started", { task_id: "a", stage: "test" }),
      ev("verification.completed", { task_id: "a", stage: "test", status: "passed" }),
      ev("verification.started", { task_id: "a", stage: "acceptance" }),
      ev("verification.completed", { task_id: "a", stage: "acceptance", status: "passed" }),
    ]);
    const cards = st.items.filter((i) => i.kind === "verification") as NoteItem[];
    expect(cards).toHaveLength(2);
    expect((cards[0].data.stages as { status: string }[]).map((x) => x.status)).toEqual(["failed"]);
    expect((cards[1].data.stages as { stage: string }[]).map((x) => x.stage)).toEqual(["test", "acceptance"]);
    expect(cards[1].data.title).toBe("Fix add");
  });

  it("gives each /test command its own card of checks", () => {
    seq = 0;
    const run = () => [
      ev("verification.started", { task_id: null, stage: "test" }),
      ev("verification.completed", { task_id: null, stage: "test", status: "passed" }),
      ev("session.summary", { text: "All checks passed (test)." }),
    ];
    const st = applyEvents(emptyTranscript(), [...run(), ...run()]);
    const cards = st.items.filter((i) => i.kind === "verification") as NoteItem[];
    expect(cards).toHaveLength(2);
    expect(cards.every((c) => (c.data.stages as unknown[]).length === 1)).toBe(true);
  });

  it("maps model ids to display names from runs", () => {
    const st = applyEvents(emptyTranscript(), quickEditEvents());
    expect(modelNames(st)).toEqual({ "fake-open": "Fake open" });
  });
});

describe("toDisplay", () => {
  it("folds read-only calls into a group and shows edit and command cards", () => {
    const s = applyEvents(emptyTranscript(), quickEditEvents());
    const kinds = toDisplay(s.items).map((d) => (d.kind === "item" ? d.item.kind : d.kind));
    expect(kinds).toEqual(["message", "message", "group", "edit", "command", "summary"]);
    const group = toDisplay(s.items).find((d) => d.kind === "group");
    expect(group && group.kind === "group" && groupLabel(group.tools)).toBe("Explored 1 file, 1 search and 1 listing");
  });

  it("hides user terminal commands from the transcript but lists them for the terminal", () => {
    seq = 0;
    const s = applyEvents(emptyTranscript(), [
      ev("tool.started", { call_id: "u", tool: "bash", args_summary: "ls", source: "user" }),
      ev("tool.started", { call_id: "a", run_id: "r", tool: "bash", args_summary: "pytest" }),
    ]);
    expect(toDisplay(s.items)).toHaveLength(1);
    expect(terminalCommands(s.items).map((t) => t.source)).toEqual(["user", "agent"]);
  });

  it("shows the agent's question as its card only, with the answer once decided (ADR 0053)", () => {
    seq = 0;
    const s = applyEvents(emptyTranscript(), [
      ev("tool.started", { call_id: "q", run_id: "r", tool: "ask_user", args_summary: "Names only?" }),
      ev("approval.requested", { approval_id: "a1", kind: "question", status: "pending", payload: { question: "Names only?" } }),
      ev("approval.decided", { approval_id: "a1", kind: "question", status: "allowed", payload: { question: "Names only?", answer: "Yes" } }),
    ]);
    const shown = toDisplay(s.items);
    expect(shown.map((d) => (d.kind === "item" ? d.item.kind : d.kind))).toEqual(["approval"]);
    const card = shown[0].kind === "item" ? (shown[0].item as NoteItem) : null;
    expect(card?.data.status).toBe("allowed");
    expect((card?.data.payload as { answer: string }).answer).toBe("Yes");
  });
});

describe("groupLabel", () => {
  const t = (tool: string, status = "ok") => ({ tool, status }) as ToolItem;
  it("pluralises and says Exploring while running", () => {
    expect(groupLabel([t("read_file"), t("read_file"), t("search")])).toBe("Explored 2 files and 1 search");
    expect(groupLabel([t("read_file", "running")])).toBe("Exploring 1 file");
    expect(groupLabel([t("todo_write")])).toBe("Explored 1 step");
  });
});

describe("toMarkdown", () => {
  it("exports messages, edits and commands", () => {
    const s = applyEvents(emptyTranscript(), quickEditEvents());
    const md = toMarkdown("Hello endpoint", s.items);
    expect(md).toContain("# Hello endpoint");
    expect(md).toContain("**You:** add a hello endpoint");
    expect(md).toContain("- Edited `app/main.py` (+5 -0)");
    expect(md).toContain("$ python -m py_compile app/main.py");
  });
});

describe("session.project (ADR 0038)", () => {
  it("adds a note when the session moves into a new project of its own", () => {
    seq = 0;
    const s = applyEvents(emptyTranscript(), [
      ev("message.created", { message_id: "u1", role: "user", content: { text: "create a ludo game", mode: "build" } }),
      ev("session.project", { project_id: "p2", project_name: "Ludo Game", from_project_id: "p1", reason: "Build a Ludo game" }),
    ]);
    const note = s.items.find((i): i is NoteItem => i.kind === "project");
    expect(note?.data).toMatchObject({ project_id: "p2", project_name: "Ludo Game" });
    expect(s.items.map((i) => i.kind)).toEqual(["message", "project"]);
  });
});
