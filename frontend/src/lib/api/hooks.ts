"use client";

/** TanStack Query hooks over the typed client (server state, plan 7.10). */
import {
  queryOptions,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
  type QueryClient,
} from "@tanstack/react-query";

import { api, ApiError, idempotencyKey, unwrap, type Schemas } from "./client";

export type Project = Schemas["ProjectOut"];
export type Session = Schemas["SessionOut"];
export type Task = Schemas["TaskOut"];
export type FileChange = Schemas["FileChangeOut"];
export type TreeEntry = Schemas["TreeEntry"];
export type Mode = "ask" | "plan" | "build";
export type Policy = "auto" | "frontier_only" | "open_only";

export const keys = {
  me: ["me"] as const,
  status: ["status"] as const,
  providerKeys: ["provider-keys"] as const,
  projects: ["projects"] as const,
  project: (id: string) => ["project", id] as const,
  projectSessions: (id: string) => ["sessions", "project", id] as const,
  recentSessions: ["sessions", "recent"] as const,
  search: (q: string) => ["sessions", "search", q] as const,
  session: (id: string) => ["session", id] as const,
  tasks: (id: string) => ["tasks", id] as const,
  task: (id: string, taskId: string) => ["tasks", id, taskId] as const,
  plan: (id: string) => ["plan", id] as const,
  changes: (id: string) => ["changes", id] as const,
  changeFile: (id: string, path: string) => ["changes", id, "file", path] as const,
  tree: (id: string, path: string) => ["tree", id, path] as const,
  file: (id: string, path: string) => ["file", id, path] as const,
  transcript: (id: string) => ["transcript", id] as const,
  usage: (q: UsageQuery) => ["usage", q] as const,
  models: ["models"] as const,
  routing: ["routing"] as const,
  evalTasks: ["evals", "tasks"] as const,
  evalRuns: ["evals", "runs"] as const,
  evalRun: (id: string) => ["evals", "run", id] as const,
  evalEstimate: (q: EvalEstimateIn) => ["evals", "estimate", q] as const,
};

export interface UsageQuery {
  from?: string;
  to?: string;
  project_id?: string;
  session_id?: string;
}
export type Usage = Schemas["UsageOut"];
export type ModelsList = Schemas["ModelsOut"];
export type Routing = Schemas["RoutingOut"];
export type RoutingSave = Schemas["RoutingIn"];
export type EvalEstimateIn = Schemas["EstimateIn"];
export type EvalRunIn = Schemas["EvalRunIn"];
export type EvalRun = Schemas["EvalRunOut"];
export type EvalRunDetail = Schemas["EvalRunDetail"];
export type EvalResult = Schemas["EvalResultOut"];
export type EvalTask = Schemas["EvalTaskOut"];
const EVAL_ACTIVE = new Set(["queued", "running", "cancelling"]);

// ------------------------------------------------------------------ auth
export function useMe() {
  return useQuery({
    queryKey: keys.me,
    queryFn: () => unwrap(api.GET("/api/v1/auth/me")),
    retry: false,
    staleTime: 5 * 60_000,
  });
}

/**
 * May this account change what belongs to the installation (keys, routing, evaluations)? With sign-up on (ADR 0047)
 * other people have accounts too. False until the account has loaded; the server decides either way.
 */
export function useIsAdmin(): boolean {
  return useMe().data?.is_admin ?? false;
}

/** Public: may people sign up, and is a worker there to run the agent (ADR 0047)? */
export function useServiceStatus() {
  return useQuery({
    queryKey: keys.status,
    queryFn: () => unwrap(api.GET("/api/v1/status")),
    refetchInterval: 60_000,
    staleTime: 30_000,
  });
}

// ------------------------------------------------------------------ provider keys (ADR 0021)
export type ProviderKey = Schemas["ProviderKeyOut"];

export function useProviderKeys() {
  return useQuery({
    queryKey: keys.providerKeys,
    queryFn: () => unwrap(api.GET("/api/v1/settings/provider-keys")),
  });
}

/** Save (value set) or remove (value null) a provider key. The reply lists every key without its value. */
export function useSetProviderKey() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ name, value }: { name: string; value: string | null }) =>
      value === null
        ? unwrap(api.DELETE("/api/v1/settings/provider-keys/{name}", { params: { path: { name } } }))
        : unwrap(api.PUT("/api/v1/settings/provider-keys/{name}", { params: { path: { name } }, body: { value } })),
    onSuccess: (data) => {
      qc.setQueryData(keys.providerKeys, data);
      qc.invalidateQueries({ queryKey: keys.me });
      qc.invalidateQueries({ queryKey: keys.models });
    },
  });
}

export function useLogin() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: { email: string; password: string }) =>
      unwrap(api.POST("/api/v1/auth/login", { body })),
    onSuccess: () => qc.invalidateQueries(),
  });
}

/** Create an account (ADR 0047). The reply signs the browser in, like useLogin. */
export function useSignUp() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: { email: string; password: string; confirmed: boolean }) =>
      unwrap(api.POST("/api/v1/auth/signup", { body })),
    onSuccess: () => qc.invalidateQueries(),
  });
}

export function useLogout() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => unwrap(api.POST("/api/v1/auth/logout")),
    onSuccess: () => {
      qc.clear();
      // eslint-disable-next-line @next/next/no-location-assign-relative-destination -- full reload drops cached user data
      window.location.assign("/sign-in");
    },
  });
}

// ------------------------------------------------------------------ projects
export function useProjects() {
  return useQuery({
    queryKey: keys.projects,
    queryFn: () => unwrap(api.GET("/api/v1/projects", { params: { query: { limit: 200 } } })),
    refetchInterval: (q) =>
      q.state.data?.items.some((p) => p.status === "importing" || p.status === "queued") ? 1500 : false,
  });
}

export function useProject(id: string) {
  return useQuery({
    queryKey: keys.project(id),
    queryFn: () => unwrap(api.GET("/api/v1/projects/{project_id}", { params: { path: { project_id: id } } })),
    enabled: Boolean(id),
  });
}

export function useCreateProject() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: Schemas["ProjectCreate"]) => unwrap(api.POST("/api/v1/projects", { body })),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.projects }),
  });
}

/**
 * "No project" (ADR 0038): the user's hidden workspace for sessions without a project of their own, read without
 * creating it (null before first use). The sidebar lists its sessions in their own group.
 */
export function useNoProject() {
  return useQuery({
    queryKey: [...keys.projects, "chat"],
    queryFn: async () => {
      try {
        return await unwrap(api.GET("/api/v1/projects/chat"));
      } catch (err) {
        if (err instanceof ApiError && err.status === 404) return null;
        throw err;
      }
    },
  });
}

/**
 * "No project": the user's hidden workspace for sessions without a project of their own, created on first use.
 * Resolves once it is ready (the first time it waits for a blank workspace, a few seconds).
 */
export function useChatProject() {
  return useMutation({
    mutationFn: async () => {
      let p = await unwrap(api.POST("/api/v1/projects/chat"));
      for (let i = 0; p.status === "importing" && i < 60; i++) {
        await new Promise((r) => setTimeout(r, 1000));
        p = await unwrap(api.GET("/api/v1/projects/{project_id}", { params: { path: { project_id: p.id } } }));
      }
      if (p.status !== "ready") throw new Error(p.error || "The workspace is not ready yet. Try again in a moment.");
      return p;
    },
  });
}

export function useUploadProject() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({ name, file }: { name: string; file: File }) => {
      const form = new FormData();
      form.append("name", name);
      form.append("file", file);
      const res = await fetch("/api/v1/projects/upload", { method: "POST", body: form, credentials: "same-origin" });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) {
        const { toApiError } = await import("./client");
        throw toApiError(res.status, body);
      }
      return body as Project;
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.projects }),
  });
}

export function useRetryImport() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) =>
      unwrap(api.POST("/api/v1/projects/{project_id}/retry-import", { params: { path: { project_id: id } } })),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.projects }),
  });
}

export function useDeleteProject() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (p: { id: string; name: string }) =>
      unwrap(
        api.DELETE("/api/v1/projects/{project_id}", {
          params: { path: { project_id: p.id }, query: { confirm: p.name } },
        }),
      ),
    onSuccess: (_, p) => {
      // Take the project out of the cached list first, so its sidebar group unmounts, then drop its own queries:
      // nothing refetches a project that is gone (a 404 before).
      qc.setQueryData<Schemas["ProjectPage"]>(keys.projects, (old) =>
        old ? { ...old, items: old.items.filter((x) => x.id !== p.id) } : old,
      );
      qc.removeQueries({ queryKey: keys.projectSessions(p.id) });
      qc.removeQueries({ queryKey: keys.project(p.id) });
      qc.invalidateQueries({ queryKey: keys.projects });
      // Its sessions may be in the recent list or a search; other projects' session lists did not change.
      qc.invalidateQueries({ queryKey: keys.recentSessions });
      qc.invalidateQueries({ queryKey: ["sessions", "search"] });
    },
  });
}

export function usePatchProject(id: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: Schemas["ProjectPatch"]) =>
      unwrap(api.PATCH("/api/v1/projects/{project_id}", { params: { path: { project_id: id } }, body })),
    onSuccess: (p) => {
      qc.setQueryData(keys.project(id), p);
      qc.invalidateQueries({ queryKey: keys.projects });
    },
  });
}

// ------------------------------------------------------------------ sessions
export const SIDEBAR_PAGE = 20;

export function useProjectSessions(projectId: string) {
  return useInfiniteQuery({
    queryKey: keys.projectSessions(projectId),
    queryFn: ({ pageParam }) =>
      unwrap(
        api.GET("/api/v1/projects/{project_id}/sessions", {
          params: {
            path: { project_id: projectId },
            query: { limit: SIDEBAR_PAGE, ...(pageParam ? { cursor: pageParam } : {}) },
          },
        }),
      ),
    initialPageParam: "" as string,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
}

export function useRecentSessions(limit = 8) {
  return useQuery({
    queryKey: [...keys.recentSessions, limit],
    queryFn: () => unwrap(api.GET("/api/v1/sessions", { params: { query: { limit } } })),
  });
}

export function useSearchSessions(query: string) {
  return useQuery({
    queryKey: keys.search(query),
    queryFn: () => unwrap(api.GET("/api/v1/sessions", { params: { query: { query, limit: 50 } } })),
    enabled: query.trim().length > 0,
  });
}

export const sessionQuery = (id: string) =>
  queryOptions({
    queryKey: keys.session(id),
    queryFn: () => unwrap(api.GET("/api/v1/sessions/{session_id}", { params: { path: { session_id: id } } })),
  });

export function useSession(id: string) {
  return useQuery({ ...sessionQuery(id), enabled: Boolean(id) });
}

export function invalidateSessionLists(qc: QueryClient) {
  return qc.invalidateQueries({ queryKey: ["sessions"] });
}

export function useCreateSession() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { projectId: string; text: string; mode: Mode; policy: Policy; mentions?: string[] }) =>
      unwrap(
        api.POST("/api/v1/projects/{project_id}/sessions", {
          params: { path: { project_id: v.projectId }, header: { "Idempotency-Key": idempotencyKey() } },
          body: { text: v.text, mode: v.mode, policy: v.policy, mentions: v.mentions ?? [] },
        }),
      ),
    onSuccess: (res) => {
      qc.setQueryData(keys.session(res.session.id), res.session);
      invalidateSessionLists(qc);
    },
  });
}

export function useSendMessage(sessionId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { text: string; mode?: Mode; policy?: Policy; mentions?: string[]; key: string }) =>
      unwrap(
        api.POST("/api/v1/sessions/{session_id}/messages", {
          params: { path: { session_id: sessionId }, header: { "Idempotency-Key": v.key } },
          body: { text: v.text, mode: v.mode, policy: v.policy, mentions: v.mentions ?? [] },
        }),
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.session(sessionId) });
      invalidateSessionLists(qc);
    },
  });
}

export function usePatchSession(id: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: Schemas["SessionPatch"]) =>
      unwrap(api.PATCH("/api/v1/sessions/{session_id}", { params: { path: { session_id: id } }, body })),
    onSuccess: (s) => {
      qc.setQueryData(keys.session(id), (old: Session | undefined) => ({ ...old, ...s }));
      invalidateSessionLists(qc);
    },
  });
}

export function useDeleteSession() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) =>
      unwrap(api.DELETE("/api/v1/sessions/{session_id}", { params: { path: { session_id: id } } })),
    onSuccess: () => invalidateSessionLists(qc),
  });
}

export function useStopSession(id: string) {
  return useMutation({
    mutationFn: () => unwrap(api.POST("/api/v1/sessions/{session_id}/stop", { params: { path: { session_id: id } } })),
  });
}

export function useResumeSession(id: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () =>
      unwrap(api.POST("/api/v1/sessions/{session_id}/resume", { params: { path: { session_id: id } } })),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.session(id) }),
  });
}

export type ApprovalChoice = "allow" | "deny" | "retry" | "skip" | "stop";

export function useDecideApproval() {
  return useMutation({
    // `answer`: the user's answer to the agent's question (kind question, ADR 0053).
    mutationFn: (v: { id: string; decision: ApprovalChoice; scope: "once" | "session"; answer?: string }) =>
      unwrap(
        api.POST("/api/v1/approvals/{approval_id}", {
          params: { path: { approval_id: v.id } },
          body: { decision: v.decision, scope: v.scope, ...(v.answer !== undefined ? { answer: v.answer } : {}) },
        }),
      ),
  });
}

export function useTasks(id: string, enabled = true) {
  return useQuery({
    queryKey: keys.tasks(id),
    queryFn: () => unwrap(api.GET("/api/v1/sessions/{session_id}/tasks", { params: { path: { session_id: id } } })),
    enabled: Boolean(id) && enabled,
  });
}

export function useTaskDetail(id: string, taskId: string, enabled = true) {
  return useQuery({
    queryKey: keys.task(id, taskId),
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/sessions/{session_id}/tasks/{task_id}", {
          params: { path: { session_id: id, task_id: taskId } },
        }),
      ),
    enabled: Boolean(id && taskId) && enabled,
  });
}

// ------------------------------------------------------------------ plans
export function usePlan(id: string, enabled = true) {
  return useQuery({
    queryKey: keys.plan(id),
    queryFn: () => unwrap(api.GET("/api/v1/sessions/{session_id}/plan", { params: { path: { session_id: id } } })),
    enabled: Boolean(id) && enabled,
  });
}

export type EditedTask = Schemas["EditedTask"];

export function useApprovePlan(sessionId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { planId: string; tasks?: EditedTask[] }) =>
      unwrap(
        api.POST("/api/v1/plans/{plan_id}/approve", {
          params: { path: { plan_id: v.planId } },
          body: { edited_tasks: v.tasks ?? null },
        }),
      ),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: keys.plan(sessionId) });
      void qc.invalidateQueries({ queryKey: keys.session(sessionId) });
    },
  });
}

export function useRejectPlan(sessionId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { planId: string; feedback: string }) =>
      unwrap(
        api.POST("/api/v1/plans/{plan_id}/reject", {
          params: { path: { plan_id: v.planId } },
          body: { feedback: v.feedback },
        }),
      ),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: keys.plan(sessionId) });
      void qc.invalidateQueries({ queryKey: keys.session(sessionId) });
    },
  });
}

// ------------------------------------------------------------------ workspace panel
export function useChanges(id: string, enabled = true) {
  return useQuery({
    queryKey: keys.changes(id),
    queryFn: () =>
      unwrap(api.GET("/api/v1/sessions/{session_id}/changes", { params: { path: { session_id: id } } })),
    enabled: Boolean(id) && enabled,
  });
}

export function useChangeFile(id: string, path: string | null) {
  return useQuery({
    queryKey: keys.changeFile(id, path ?? ""),
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/sessions/{session_id}/changes/file", {
          params: { path: { session_id: id }, query: { path: path ?? "" } },
        }),
      ),
    enabled: Boolean(id && path),
  });
}

export function useTree(id: string, path: string, enabled = true) {
  return useQuery({
    queryKey: keys.tree(id, path),
    queryFn: () =>
      unwrap(api.GET("/api/v1/sessions/{session_id}/tree", { params: { path: { session_id: id }, query: { path } } })),
    enabled: Boolean(id) && enabled,
  });
}

export function useFile(id: string, path: string | null) {
  return useQuery({
    queryKey: keys.file(id, path ?? ""),
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/sessions/{session_id}/file", {
          params: { path: { session_id: id }, query: { path: path ?? "" } },
        }),
      ),
    enabled: Boolean(id && path),
  });
}

function useWorkspaceInvalidation(id: string) {
  const qc = useQueryClient();
  return () => {
    qc.invalidateQueries({ queryKey: keys.changes(id) });
    qc.invalidateQueries({ queryKey: ["tree", id] });
    qc.invalidateQueries({ queryKey: ["file", id] });
    qc.invalidateQueries({ queryKey: keys.tasks(id) });
  };
}

export function useRevertFile(id: string) {
  const refresh = useWorkspaceInvalidation(id);
  return useMutation({
    mutationFn: (v: { path: string; force?: boolean }) =>
      unwrap(
        api.POST("/api/v1/sessions/{session_id}/changes/revert", {
          params: { path: { session_id: id } },
          body: { path: v.path, force: v.force ?? false },
        }),
      ),
    onSuccess: refresh,
  });
}

export function useUndo(id: string) {
  const refresh = useWorkspaceInvalidation(id);
  return useMutation({
    mutationFn: () => unwrap(api.POST("/api/v1/sessions/{session_id}/undo", { params: { path: { session_id: id } } })),
    onSuccess: refresh,
  });
}

export function useMerge(id: string) {
  const refresh = useWorkspaceInvalidation(id);
  return useMutation({
    mutationFn: () =>
      unwrap(api.POST("/api/v1/sessions/{session_id}/merge", { params: { path: { session_id: id } } })),
    onSuccess: refresh,
  });
}

export type PushInput = Schemas["PushIn"];
export type PushResult = Schemas["PushOut"];

/** Commit the session's work and push its branch to a git remote (ADR 0020). */
export function usePush(id: string, projectId: string) {
  const qc = useQueryClient();
  const refresh = useWorkspaceInvalidation(id);
  return useMutation({
    mutationFn: (body: PushInput) =>
      unwrap(api.POST("/api/v1/sessions/{session_id}/push", { params: { path: { session_id: id } }, body })),
    onSuccess: () => {
      refresh();
      if (projectId) qc.invalidateQueries({ queryKey: keys.project(projectId) });
    },
  });
}

export function useSaveFile(id: string) {
  const qc = useQueryClient();
  const refresh = useWorkspaceInvalidation(id);
  return useMutation({
    mutationFn: (v: { path: string; content: string; base_hash: string | null; force?: boolean }) =>
      unwrap(
        api.PUT("/api/v1/sessions/{session_id}/file", {
          params: { path: { session_id: id } },
          body: { path: v.path, content: v.content, base_hash: v.base_hash, force: v.force ?? false },
        }),
      ),
    onSuccess: (_res, v) => {
      qc.invalidateQueries({ queryKey: keys.file(id, v.path) });
      refresh();
    },
  });
}

export function useRunCommand(id: string) {
  return useMutation({
    mutationFn: (command: string) =>
      unwrap(
        api.POST("/api/v1/sessions/{session_id}/terminal", {
          params: { path: { session_id: id } },
          body: { command },
        }),
      ),
  });
}

export function useStopCommand(id: string) {
  return useMutation({
    mutationFn: () =>
      unwrap(api.POST("/api/v1/sessions/{session_id}/terminal/stop", { params: { path: { session_id: id } } })),
  });
}

/** Every file of the worktree, for the composer's @ picker. */
export function useFileList(id: string, enabled = true) {
  return useQuery({
    queryKey: ["files", id] as const,
    queryFn: () => unwrap(api.GET("/api/v1/sessions/{session_id}/files", { params: { path: { session_id: id } } })),
    enabled: Boolean(id) && enabled,
    staleTime: 30_000,
  });
}

/** Every file at a project's default-branch HEAD, for the @ picker on Home (no session yet). */
export function useProjectFileList(projectId: string, enabled = true) {
  return useQuery({
    queryKey: ["files", "project", projectId] as const,
    queryFn: () =>
      unwrap(api.GET("/api/v1/projects/{project_id}/files", { params: { path: { project_id: projectId } } })),
    enabled: Boolean(projectId) && enabled,
    staleTime: 60_000,
  });
}

// ------------------------------------------------------------------ usage, models, routing (M8)
/** How often the Usage page refreshes while it is visible (ADR 0036). A hidden tab does not poll. */
export const LIVE_USAGE_MS = 10_000;

export function useUsage(q: UsageQuery, enabled = true, live = false) {
  return useQuery({
    queryKey: keys.usage(q),
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/usage", {
          params: { query: { from: q.from, to: q.to, project_id: q.project_id, session_id: q.session_id } },
        }),
      ),
    enabled,
    refetchInterval: live ? LIVE_USAGE_MS : false,
    refetchOnWindowFocus: live,
  });
}

export function useModels() {
  return useQuery({ queryKey: keys.models, queryFn: () => unwrap(api.GET("/api/v1/models")) });
}

export function useTestModel() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (endpointId: string) =>
      unwrap(api.POST("/api/v1/models/{endpoint_id}/test", { params: { path: { endpoint_id: endpointId } } })),
    onSettled: () => qc.invalidateQueries({ queryKey: keys.models }),
  });
}

export function useRefreshModels() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => unwrap(api.POST("/api/v1/models/refresh")),
    onSettled: () => qc.invalidateQueries({ queryKey: keys.models }),
  });
}

export function useSetEndpointEnabled() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { endpointId: string; enabled: boolean }) =>
      unwrap(
        api.POST("/api/v1/models/{endpoint_id}/enabled", {
          params: { path: { endpoint_id: v.endpointId } },
          body: { enabled: v.enabled },
        }),
      ),
    onSuccess: (data) => {
      qc.setQueryData(keys.models, data);
      void qc.invalidateQueries({ queryKey: keys.routing });
    },
  });
}

export function useRouting() {
  return useQuery({ queryKey: keys.routing, queryFn: () => unwrap(api.GET("/api/v1/routing")) });
}

export function useSaveRouting() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: RoutingSave) => unwrap(api.PUT("/api/v1/routing", { body })),
    onSuccess: (data) => {
      qc.setQueryData(keys.routing, data);
      void qc.invalidateQueries({ queryKey: keys.models });
    },
  });
}

export function useResetRouting() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => unwrap(api.DELETE("/api/v1/routing")),
    onSuccess: (data) => {
      qc.setQueryData(keys.routing, data);
      void qc.invalidateQueries({ queryKey: keys.models });
    },
  });
}

// ---------------------------------------------------------------- evals (M9)
/** Tasks of a dataset (a folder under evals/); the API's default dataset when none is given. */
export function useEvalTasks(dataset?: string) {
  return useQuery({
    queryKey: [...keys.evalTasks, dataset ?? ""],
    queryFn: () => unwrap(api.GET("/api/v1/evals/tasks", { params: { query: dataset ? { dataset } : {} } })),
  });
}

export function useEvalEstimate(q: EvalEstimateIn, enabled = true) {
  return useQuery({
    queryKey: keys.evalEstimate(q),
    queryFn: () => unwrap(api.POST("/api/v1/evals/estimate", { body: q })),
    enabled: enabled && q.profiles.length > 0,
  });
}

/** Runs; polls every 5 s while one is active. */
export function useEvalRuns() {
  return useQuery({
    queryKey: keys.evalRuns,
    queryFn: () => unwrap(api.GET("/api/v1/evals")),
    refetchInterval: (query) => (query.state.data?.items.some((r) => EVAL_ACTIVE.has(r.status)) ? 5000 : false),
  });
}

/** One run with its results; polls every 5 s while it is active. */
export function useEvalRun(id: string) {
  return useQuery({
    queryKey: keys.evalRun(id),
    queryFn: () => unwrap(api.GET("/api/v1/evals/{run_id}", { params: { path: { run_id: id } } })),
    refetchInterval: (query) => (query.state.data && EVAL_ACTIVE.has(query.state.data.status) ? 5000 : false),
  });
}

export function useStartEval() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: EvalRunIn) => unwrap(api.POST("/api/v1/evals", { body })),
    onSettled: () => qc.invalidateQueries({ queryKey: keys.evalRuns }),
  });
}

export function useCancelEval() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => unwrap(api.POST("/api/v1/evals/{run_id}/cancel", { params: { path: { run_id: id } } })),
    onSettled: (_d, _e, id) => {
      qc.invalidateQueries({ queryKey: keys.evalRuns });
      qc.invalidateQueries({ queryKey: keys.evalRun(id) });
    },
  });
}

export const isEvalActive = (status: string) => EVAL_ACTIVE.has(status);
