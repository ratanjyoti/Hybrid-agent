"use client";

/** TanStack Query hooks over the typed client (server state, plan 7.10). */
import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
  type QueryClient,
} from "@tanstack/react-query";

import { api, idempotencyKey, unwrap, type Schemas } from "./client";

export type Project = Schemas["ProjectOut"];
export type Session = Schemas["SessionOut"];
export type Task = Schemas["TaskOut"];
export type FileChange = Schemas["FileChangeOut"];
export type TreeEntry = Schemas["TreeEntry"];
export type Mode = "ask" | "plan" | "build";
export type Policy = "auto" | "frontier_only" | "open_only";

export const keys = {
  me: ["me"] as const,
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
};

// ------------------------------------------------------------------ auth
export function useMe() {
  return useQuery({
    queryKey: keys.me,
    queryFn: () => unwrap(api.GET("/api/v1/auth/me")),
    retry: false,
    staleTime: 5 * 60_000,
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
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.projects });
      qc.invalidateQueries({ queryKey: ["sessions"] });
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

export function useSession(id: string) {
  return useQuery({
    queryKey: keys.session(id),
    queryFn: () => unwrap(api.GET("/api/v1/sessions/{session_id}", { params: { path: { session_id: id } } })),
    enabled: Boolean(id),
  });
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
    mutationFn: (v: { id: string; decision: ApprovalChoice; scope: "once" | "session" }) =>
      unwrap(
        api.POST("/api/v1/approvals/{approval_id}", {
          params: { path: { approval_id: v.id } },
          body: { decision: v.decision, scope: v.scope },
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
