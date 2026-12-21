import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { api } from "@/lib/api/client";
import { keys, useDeleteProject, useProjects, useProjectSessions } from "@/lib/api/hooks";

const ok = (data: unknown) => ({ data, response: new Response(null, { status: 200 }) });
let items: { id: string; name: string; status: string }[];
let gets: string[];

/** The sidebar's shape: one group per project, each loading its own sessions. */
function Group({ id }: { id: string }) {
  useProjectSessions(id);
  return <li>{id}</li>;
}

function Sidebar() {
  const projects = useProjects();
  const del = useDeleteProject();
  return (
    <>
      <ul>{projects.data?.items.map((p) => <Group key={p.id} id={p.id} />)}</ul>
      <button onClick={() => del.mutate({ id: "p1", name: "one" })}>delete</button>
      {del.isSuccess && <p>deleted</p>}
    </>
  );
}

describe("useDeleteProject (projects-import-8)", () => {
  beforeEach(() => {
    items = [
      { id: "p1", name: "one", status: "ready" },
      { id: "p2", name: "two", status: "ready" },
    ];
    gets = [];
    vi.spyOn(api, "GET").mockImplementation((async (path: string, init?: { params?: { path?: { project_id?: string } } }) => {
      const pid = init?.params?.path?.project_id;
      gets.push(pid ? `${path}:${pid}` : path);
      if (path === "/api/v1/projects") return ok({ items, next_cursor: null });
      return ok({ items: [], next_cursor: null });
    }) as never);
    vi.spyOn(api, "DELETE").mockImplementation((async () => {
      items = items.filter((p) => p.id !== "p1");
      return { data: undefined, response: new Response(null, { status: 204 }) };
    }) as never);
  });
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("never asks for the deleted project's sessions again, and drops its cached queries", async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    qc.setQueryData(keys.project("p1"), { id: "p1" });
    render(
      <QueryClientProvider client={qc}>
        <Sidebar />
      </QueryClientProvider>,
    );
    await screen.findByText("p2");
    await waitFor(() => expect(gets.filter((g) => g.endsWith("/sessions:p1"))).toHaveLength(1));

    fireEvent.click(screen.getByRole("button", { name: "delete" }));
    await screen.findByText("deleted");
    await waitFor(() => expect(screen.queryByText("p1")).toBeNull());
    await waitFor(() => expect(gets.filter((g) => g === "/api/v1/projects")).toHaveLength(2));

    expect(gets.filter((g) => g.endsWith("/sessions:p1"))).toHaveLength(1);
    // Other projects' session lists did not change, so they are not fetched again.
    expect(gets.filter((g) => g.endsWith("/sessions:p2"))).toHaveLength(1);
    expect(qc.getQueryCache().find({ queryKey: keys.projectSessions("p1") })).toBeUndefined();
    expect(qc.getQueryCache().find({ queryKey: keys.project("p1") })).toBeUndefined();
  });
});
