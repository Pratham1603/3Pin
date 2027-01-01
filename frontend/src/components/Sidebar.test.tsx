import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import {
  createMemoryRouter,
  RouterProvider,
} from "react-router-dom";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from "vitest";

import { Sidebar } from "./Sidebar";
import {
  makeAgent,
  makeThread,
  renderWithProviders,
} from "../test/utils";

const CONFIG = {
  configured: true,
  allowed_workspace_roots: ["C:\\sandbox"],
  worktree_root: null,
  broad_root_warnings: [],
};

let threads = [
  makeThread({
    id: "a",
    title: "Alpha task",
    source_workspace: "C:\\work\\alpha",
    workspace: "C:\\work\\alpha",
    updated_at: "2026-01-03T00:00:00Z",
  }),
  makeThread({
    id: "b",
    title: "Beta task",
    source_workspace: "C:\\work\\alpha",
    workspace: "C:\\work\\alpha",
    updated_at: "2026-01-02T00:00:00Z",
  }),
  makeThread({
    id: "c",
    title: "Gamma task",
    source_workspace: "C:\\work\\gamma",
    workspace: "C:\\work\\gamma",
    updated_at: "2026-01-01T00:00:00Z",
  }),
];

const server = setupServer(
  http.get("*/api/config", () => HttpResponse.json(CONFIG)),
  http.get("*/api/agents", () => HttpResponse.json([makeAgent()])),
  http.get("*/api/threads", () => HttpResponse.json(threads)),
  http.post("*/api/threads", async ({ request }) => {
    const body = (await request.json()) as {
      title: string;
      agent: string;
      workspace: string;
    };
    const created = makeThread({
      id: "created",
      title: body.title,
      agent: body.agent,
      workspace: body.workspace,
      source_workspace: body.workspace,
    });
    threads = [created, ...threads];
    return HttpResponse.json(created, { status: 201 });
  }),
  http.patch("*/api/threads/:threadId", async ({ params, request }) => {
    const body = (await request.json()) as { title?: string };
    const current = threads.find((thread) => thread.id === params.threadId);
    if (!current) {
      return HttpResponse.json({ detail: "Thread not found." }, { status: 404 });
    }
    const updated = { ...current, ...(body.title ? { title: body.title } : {}) };
    threads = threads.map((thread) =>
      thread.id === updated.id ? updated : thread,
    );
    return HttpResponse.json(updated);
  }),
  http.delete("*/api/threads/:threadId", ({ params }) => {
    threads = threads.filter((thread) => thread.id !== params.threadId);
    return new HttpResponse(null, { status: 204 });
  }),
);

beforeAll(() => server.listen());
beforeEach(() => {
  threads = [
    makeThread({
      id: "a",
      title: "Alpha task",
      source_workspace: "C:\\work\\alpha",
      workspace: "C:\\work\\alpha",
      updated_at: "2026-01-03T00:00:00Z",
    }),
    makeThread({
      id: "b",
      title: "Beta task",
      source_workspace: "C:\\work\\alpha",
      workspace: "C:\\work\\alpha",
      updated_at: "2026-01-02T00:00:00Z",
    }),
    makeThread({
      id: "c",
      title: "Gamma task",
      source_workspace: "C:\\work\\gamma",
      workspace: "C:\\work\\gamma",
      updated_at: "2026-01-01T00:00:00Z",
    }),
  ];
});
afterEach(() => server.resetHandlers());
afterAll(() => server.close());

function renderSidebar(initialPath = "/") {
  const router = createMemoryRouter(
    [
      {
        path: "/",
        element: (
          <>
            <Sidebar />
            <div data-testid="page">home</div>
          </>
        ),
      },
      {
        path: "/threads/:threadId",
        element: (
          <>
            <Sidebar />
            <div data-testid="page">thread page</div>
          </>
        ),
      },
    ],
    { initialEntries: [initialPath] },
  );
  return renderWithProviders(<RouterProvider router={router} />);
}

describe("Sidebar", () => {
  it("groups threads by project folder and filters by search", async () => {
    const user = userEvent.setup();
    renderSidebar();

    expect(await screen.findByText("Alpha task")).toBeInTheDocument();
    expect(screen.getByText("Beta task")).toBeInTheDocument();
    expect(screen.getByText("Gamma task")).toBeInTheDocument();
    expect(screen.getByText("alpha")).toBeInTheDocument();
    expect(screen.getByText("gamma")).toBeInTheDocument();
    expect(screen.getByText("2")).toBeInTheDocument();

    const search = screen.getByRole("searchbox", { name: "Search threads" });
    await user.type(search, "gamma");
    expect(screen.queryByText("Alpha task")).not.toBeInTheDocument();
    expect(screen.getByText("Gamma task")).toBeInTheDocument();

    await user.clear(search);
    await user.type(search, "missing");
    expect(screen.getByText("No matching threads.")).toBeInTheDocument();
  });

  it("renames a thread inline", async () => {
    const user = userEvent.setup();
    let patchBody: unknown = null;
    server.use(
      http.patch("*/api/threads/:threadId", async ({ params, request }) => {
        patchBody = await request.json();
        const current = threads.find((thread) => thread.id === params.threadId);
        const updated = makeThread({
          ...current,
          id: "a",
          title: "Renamed task",
        });
        threads = threads.map((thread) =>
          thread.id === updated.id ? updated : thread,
        );
        return HttpResponse.json(updated);
      }),
    );
    renderSidebar();

    await screen.findByText("Alpha task");
    await user.click(screen.getByRole("button", { name: "Rename Alpha task" }));
    const input = screen.getByLabelText("Rename Alpha task");
    await user.clear(input);
    await user.type(input, "Renamed task");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => {
      expect(patchBody).toEqual({ title: "Renamed task" });
    });
    expect(await screen.findByText("Renamed task")).toBeInTheDocument();
  });

  it("requires confirmation before deleting and navigates away from an active thread", async () => {
    const user = userEvent.setup();
    let deleteCalls = 0;
    server.use(
      http.delete("*/api/threads/:threadId", ({ params }) => {
        deleteCalls += 1;
        threads = threads.filter((thread) => thread.id !== params.threadId);
        return new HttpResponse(null, { status: 204 });
      }),
    );
    renderSidebar("/threads/b");

    await screen.findByText("Beta task");
    await user.click(screen.getByRole("button", { name: "Delete Beta task" }));
    const dialog = screen.getByRole("dialog", { name: "Delete thread?" });
    expect(within(dialog).getByText("Beta task")).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(deleteCalls).toBe(0);

    await user.click(screen.getByRole("button", { name: "Delete Beta task" }));
    const confirmDialog = screen.getByRole("dialog", {
      name: "Delete thread?",
    });
    await user.click(
      within(confirmDialog).getByRole("button", { name: "Confirm delete" }),
    );

    await waitFor(() => {
      expect(deleteCalls).toBe(1);
    });
    expect(await screen.findByTestId("page")).toHaveTextContent("home");
    expect(screen.getByText("Thread deleted.")).toBeInTheDocument();
  });

  it("creates a new thread and opens it", async () => {
    const user = userEvent.setup();
    let postBody: unknown = null;
    server.use(
      http.post("*/api/threads", async ({ request }) => {
        postBody = await request.json();
        const created = makeThread({
          id: "created",
          title: "New thread",
          workspace: "C:\\sandbox",
          source_workspace: "C:\\sandbox",
        });
        return HttpResponse.json(created, { status: 201 });
      }),
    );
    renderSidebar();

    await screen.findByText("Alpha task");
    const newButton = screen.getByRole("button", { name: "+ New thread" });
    await waitFor(() => {
      expect(newButton).toBeEnabled();
    });
    await user.click(newButton);

    await waitFor(() => {
      expect(postBody).toEqual({
        title: "New thread",
        agent: "fake",
        workspace: "C:\\sandbox",
      });
    });
    expect(await screen.findByTestId("page")).toHaveTextContent("thread page");
  });

  it("locks rename and delete for a running thread", async () => {
    server.use(
      http.get("*/api/threads", () =>
        HttpResponse.json([
          makeThread({
            id: "running-thread",
            title: "Running task",
            status: "running",
            active_run_id: "r1",
          }),
        ]),
      ),
    );
    renderSidebar();

    expect(await screen.findByText("Running task")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Rename Running task" }),
    ).toBeDisabled();
    expect(
      screen.getByRole("button", { name: "Delete Running task" }),
    ).toBeDisabled();
    expect(screen.getByLabelText("Status: running")).toBeInTheDocument();
  });

  it("shows a query error with retry", async () => {
    const user = userEvent.setup();
    let failed = false;
    server.use(
      http.get("*/api/threads", () => {
        if (!failed) {
          failed = true;
          return HttpResponse.json(
            { detail: "Storage unavailable." },
            { status: 500 },
          );
        }
        return HttpResponse.json(threads);
      }),
    );
    renderSidebar();

    expect(await screen.findByText("Storage unavailable.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("Alpha task")).toBeInTheDocument();
  });
});
