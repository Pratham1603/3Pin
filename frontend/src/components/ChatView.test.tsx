import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import {
  createMemoryRouter,
  RouterProvider,
} from "react-router-dom";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { ThreadPage } from "../pages/ThreadPage";
import {
  FakeEventSource,
  makeAgent,
  makeEvent,
  makeMessage,
  makePendingApproval,
  makeThread,
  makeThreadDetail,
  renderWithProviders,
} from "../test/utils";

const CONFIG = {
  configured: true,
  allowed_workspace_roots: ["C:\\work"],
  worktree_root: null,
  broad_root_warnings: [],
};

let detail = makeThreadDetail();

const server = setupServer(
  http.get("*/api/config", () => HttpResponse.json(CONFIG)),
  http.get("*/api/agents", () => HttpResponse.json([makeAgent()])),
  http.get("*/api/threads", () => HttpResponse.json([makeThread()])),
  http.get("*/api/threads/:threadId", () => HttpResponse.json(detail)),
);

beforeAll(() => server.listen());
beforeEach(() => {
  FakeEventSource.instances = [];
  detail = makeThreadDetail();
});
afterEach(() => {
  server.resetHandlers();
  vi.unstubAllGlobals();
  document.title = "";
});
afterAll(() => server.close());

function renderThread() {
  const router = createMemoryRouter(
    [{ path: "/threads/:threadId", element: <ThreadPage /> }],
    { initialEntries: ["/threads/t1"] },
  );
  return renderWithProviders(<RouterProvider router={router} />);
}

describe("ThreadPage chat view", () => {
  it("renders empty state, settings, messages, status, and sanitized markdown", async () => {
    detail = makeThreadDetail({
      title: "Fix parser",
      messages: [
        makeMessage({ id: "m1", role: "user", content: "Please fix it" }),
        makeMessage({
          id: "m2",
          role: "assistant",
          content:
            "**Done** with `code`:\n\n```ts\nconst answer = 42;\n```\n<script>alert(1)</script>",
        }),
      ],
    });

    const { container } = renderThread();

    expect(
      await screen.findByRole("heading", { name: "Fix parser" }),
    ).toBeInTheDocument();
    expect(screen.getByText("C:\\work\\project")).toBeInTheDocument();
    expect(screen.getByText("Idle")).toBeInTheDocument();
    expect(screen.getByLabelText("Message the agent")).toBeEnabled();
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "New conversation" })).toBeEnabled();
    expect(screen.getByLabelText("Agent")).toHaveValue("fake");
    expect(screen.getByLabelText("Project folder")).toHaveValue(
      "C:\\work\\project",
    );
    expect(screen.getByText("Please fix it")).toBeInTheDocument();
    expect(screen.getByText("Done")).toBeInTheDocument();
    expect(container.querySelector(".hljs-keyword")).not.toBeNull();
    expect(
      container.querySelector("pre code")?.textContent,
    ).toContain("const answer = 42;");
    expect(container.querySelector("script")).toBeNull();
    expect(screen.queryByText(/alert\(1\)/)).toBeNull();
  });

  it("shows the chat empty state and run errors", async () => {
    detail = makeThreadDetail({
      status: "error",
      last_error: "Agent exploded",
    });
    renderThread();

    expect(
      await screen.findByText("Run error: Agent exploded"),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Send a message below to start the agent."),
    ).toBeInTheDocument();
    expect(screen.getByText("Error")).toBeInTheDocument();
  });

  it("sends a message, renders streamed live blocks, and shows final usage", async () => {
    const user = userEvent.setup();
    vi.stubGlobal("EventSource", FakeEventSource);
    let sentBody: unknown = null;

    const userMessage = makeMessage({
      id: "m-user",
      role: "user",
      content: "Hello agent",
    });
    const assistantMessage = makeMessage({
      id: "m-assistant",
      role: "assistant",
      content: "Final answer",
    });

    server.use(
      http.post("*/api/threads/t1/messages", async ({ request }) => {
        sentBody = await request.json();
        detail = {
          ...detail,
          status: "running",
          active_run_id: "r1",
          messages: [userMessage],
        };
        return HttpResponse.json(
          { thread_id: "t1", run_id: "r1", message: userMessage },
          { status: 202 },
        );
      }),
    );

    const { container } = renderThread();

    const input = await screen.findByLabelText("Message the agent");
    await user.type(input, "Hello agent");
    await user.click(screen.getByRole("button", { name: "Send" }));

    await waitFor(() => {
      expect(FakeEventSource.instances).toHaveLength(1);
    });
    expect(sentBody).toEqual({ content: "Hello agent" });
    expect(FakeEventSource.instances[0]?.url).toBe(
      "/api/threads/t1/events/stream",
    );
    expect(screen.getByText("Running")).toBeInTheDocument();
    expect(sizeInputDisabled(input)).toBe(true);
    expect(screen.getByRole("button", { name: "Stop" })).toBeInTheDocument();
    expect(screen.getByText("Stuck? Stop and retry.")).toBeInTheDocument();

    const source = FakeEventSource.instances[0];
    act(() => {
      source?.emitAgent(
        makeEvent({
          id: "e1:1",
          run_id: "r1",
          type: "status",
          text: "Resumed prior agent context.",
        }),
      );
      source?.emitAgent(
        makeEvent({
          id: "e1:2",
          run_id: "r1",
          type: "thought",
          text: "Thinking about it",
        }),
      );
      source?.emitAgent(
        makeEvent({
          id: "e1:3",
          run_id: "r1",
          type: "text",
          text: "Streaming **answer**",
        }),
      );
      source?.emitAgent(
        makeEvent({
          id: "e1:4",
          run_id: "r1",
          type: "tool_start",
          tool_name: "read_file",
          text: "Read config",
          metadata: { tool_call_id: "tc1" },
        }),
      );
      source?.emitAgent(
        makeEvent({
          id: "e1:5",
          run_id: "r1",
          type: "tool_end",
          tool_name: "read_file",
          tool_output: "file contents",
          metadata: { tool_call_id: "tc1" },
        }),
      );
      source?.emitAgent(
        makeEvent({
          id: "e1:6",
          run_id: "r1",
          type: "permission_request",
          metadata: {
            permission: { tool_kind: "edit", title: "Edit file" },
          },
        }),
      );
      source?.emitAgent(
        makeEvent({
          id: "e1:7",
          run_id: "r1",
          type: "status",
          text: "Context usage: 10/100 tokens",
          metadata: { kind: "usage" },
        }),
      );
    });

    expect(
      screen.getByText("Resumed prior agent context."),
    ).toBeInTheDocument();
    const thinking = screen.getByText("Thinking…").closest("details");
    expect(thinking).not.toBeNull();
    expect(thinking).not.toHaveAttribute("open");
    expect(screen.getByText("Thinking about it")).toBeInTheDocument();
    expect(screen.getByText("Streaming")).toBeInTheDocument();
    expect(screen.getByText("answer")).toBeInTheDocument();
    expect(screen.getByText("read_file")).toBeInTheDocument();
    expect(screen.getByText("OK")).toBeInTheDocument();
    expect(screen.getByText("file contents")).toBeInTheDocument();
    expect(
      screen.getByText("Permission requested (edit): Edit file"),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Context usage: 10/100 tokens"),
    ).toBeInTheDocument();
    expect(container.querySelector("details")).not.toHaveAttribute("open");

    detail = {
      ...detail,
      title: "Hello agent",
      status: "idle",
      active_run_id: null,
      messages: [userMessage, assistantMessage],
    };
    act(() => {
      source?.emitAgent(
        makeEvent({
          id: "e1:8",
          run_id: "r1",
          type: "done",
          metadata: {
            usage: { inputTokens: 10, outputTokens: 5, totalTokens: 15 },
          },
        }),
      );
    });

    expect(await screen.findByText("Final answer")).toBeInTheDocument();
    expect(await screen.findByText("Idle")).toBeInTheDocument();
    expect(
      await screen.findByText("Token usage: 15 total (10 in · 5 out)"),
    ).toBeInTheDocument();
    expect(source?.close).toHaveBeenCalled();
    expect(sizeInputDisabled(input)).toBe(false);
    expect(screen.getByRole("button", { name: "Send" })).toBeInTheDocument();
  });

  it("shows an error toast and keeps the draft when sending fails", async () => {
    const user = userEvent.setup();
    vi.stubGlobal("EventSource", FakeEventSource);
    server.use(
      http.post("*/api/threads/t1/messages", () =>
        HttpResponse.json(
          { detail: "Workspace is not allowed." },
          { status: 422 },
        ),
      ),
    );

    renderThread();

    const input = await screen.findByLabelText("Message the agent");
    await user.type(input, "Hello agent");
    await user.click(screen.getByRole("button", { name: "Send" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Workspace is not allowed.",
    );
    expect(input).toHaveValue("Hello agent");
    expect(FakeEventSource.instances).toHaveLength(0);
    expect(screen.getByText("Idle")).toBeInTheDocument();
  });

  it("stops a running thread and reports stream disconnects", async () => {
    const user = userEvent.setup();
    vi.stubGlobal("EventSource", FakeEventSource);
    let stopCalled = false;
    detail = makeThreadDetail({
      status: "running",
      active_run_id: "r1",
      messages: [makeMessage({ id: "m1", role: "user", content: "Work" })],
    });

    server.use(
      http.post("*/api/threads/t1/stop", () => {
        stopCalled = true;
        return HttpResponse.json(
          makeThread({ status: "stopped", active_run_id: null }),
        );
      }),
    );

    renderThread();
    await waitFor(() => {
      expect(FakeEventSource.instances).toHaveLength(1);
    });
    expect(await screen.findByLabelText("Agent")).toBeDisabled();
    expect(screen.getByLabelText("Project folder")).toBeDisabled();
    expect(
      screen.getByRole("button", { name: "New conversation" }),
    ).toBeDisabled();

    const source = FakeEventSource.instances[0];
    act(() => {
      source?.emit("error", new Event("error"));
    });
    expect(
      await screen.findByText("Live updates disconnected. Reconnecting…"),
    ).toBeInTheDocument();

    detail = {
      ...detail,
      status: "stopped",
      active_run_id: null,
      messages: [
        ...detail.messages,
        makeMessage({ id: "m2", role: "assistant", content: "Partial answer" }),
      ],
    };

    await user.click(screen.getByRole("button", { name: "Stop" }));
    await waitFor(() => {
      expect(stopCalled).toBe(true);
    });
    expect(await screen.findByText("Stopped the run.")).toBeInTheDocument();
    expect(await screen.findByText("Partial answer")).toBeInTheDocument();
    expect(await screen.findByText("Stopped")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Send" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "New conversation" }),
    ).toBeEnabled();
    expect(screen.getByLabelText("Agent")).toBeEnabled();
    expect(source?.close).toHaveBeenCalled();
  });

  it("shows approval notification and title badge for streamed permission requests", async () => {
    const user = userEvent.setup();
    document.title = "3PIN";
    vi.stubGlobal("EventSource", FakeEventSource);

    const pending = makePendingApproval({
      request_id: "req-9",
      tool_kind: "execute",
      title: "Run tests",
      summary: "npm test",
      file_paths: [],
      raw_details: {
        rawInput: { CommandLine: "npm test" },
      },
    });
    let posted: unknown = null;

    detail = makeThreadDetail({
      title: "Approval thread",
      status: "running",
      active_run_id: "r1",
      messages: [makeMessage({ id: "m1", role: "user", content: "Run tests" })],
    });

    server.use(
      http.post("*/api/threads/t1/approvals", async ({ request }) => {
        posted = await request.json();
        detail = {
          ...detail,
          awaiting_approval: false,
          pending_approval: null,
        };
        return HttpResponse.json(
          makeThread({
            title: "Approval thread",
            status: "running",
            active_run_id: "r1",
            awaiting_approval: false,
            pending_approval: null,
          }),
        );
      }),
    );

    renderThread();
    await waitFor(() => {
      expect(FakeEventSource.instances).toHaveLength(1);
    });
    expect(
      screen.queryByRole("heading", { name: "Approval required" }),
    ).toBeNull();
    expect(document.title).toBe("Approval thread · 3PIN");

    const source = FakeEventSource.instances[0];
    detail = {
      ...detail,
      awaiting_approval: true,
      pending_approval: pending,
    };
    act(() => {
      source?.emitAgent(
        makeEvent({
          id: "e1:1",
          run_id: "r1",
          type: "permission_request",
          metadata: { permission: pending },
        }),
      );
    });

    expect(
      await screen.findByRole("heading", { name: "Approval required" }),
    ).toBeInTheDocument();
    expect(screen.getByText("Runs a command")).toBeInTheDocument();
    expect(screen.getByLabelText("Command")).toHaveTextContent("npm test");
    expect(
      await screen.findByText("Approval required: Run tests"),
    ).toBeInTheDocument();
    expect(document.title).toBe(
      "(1) Approval required · Approval thread · 3PIN",
    );
    expect(screen.queryByText(/always allow/i)).toBeNull();

    const approve = screen.getByRole("button", { name: "Approve" });
    const decline = screen.getByRole("button", { name: "Decline" });
    expect(approve).toBeEnabled();
    expect(decline).toBeEnabled();
    await user.click(approve);

    await waitFor(() => {
      expect(posted).toEqual({
        request_id: "req-9",
        decision: "approve",
      });
    });
    await waitFor(() => {
      expect(
        screen.queryByRole("heading", { name: "Approval required" }),
      ).toBeNull();
    });
    expect(document.title).toBe("Approval thread · 3PIN");
    expect(await screen.findByText("Approved once.")).toBeInTheDocument();
    expect(FakeEventSource.instances).toHaveLength(1);
  });

  it("switches between Chat and Changes tabs and loads diffs on demand", async () => {
    const user = userEvent.setup();
    let diffCalls = 0;
    detail = makeThreadDetail({ title: "Tabbed thread" });

    server.use(
      http.get("*/api/threads/t1/diff", () => {
        diffCalls += 1;
        return HttpResponse.json({
          is_git_repo: true,
          diff: [
            "diff --git a/src/a.ts b/src/a.ts",
            "--- a/src/a.ts",
            "+++ b/src/a.ts",
            "@@ -1 +1 @@",
            "-old",
            "+new",
          ].join("\n"),
          untracked_files: [],
          untracked_previews: {},
          untracked_skipped: {},
          truncated: false,
        });
      }),
    );

    renderThread();
    expect(
      await screen.findByRole("heading", { name: "Tabbed thread" }),
    ).toBeInTheDocument();
    const chatTab = screen.getByRole("tab", { name: "Chat" });
    const changesTab = screen.getByRole("tab", { name: "Changes" });
    expect(chatTab).toHaveAttribute("aria-selected", "true");
    expect(changesTab).toHaveAttribute("aria-selected", "false");
    expect(diffCalls).toBe(0);
    expect(screen.getByRole("button", { name: "Send" })).toBeInTheDocument();

    await user.click(changesTab);

    expect(
      await screen.findByRole("region", { name: "Diff for src/a.ts" }),
    ).toBeInTheDocument();
    expect(diffCalls).toBe(1);
    expect(changesTab).toHaveAttribute("aria-selected", "true");
    expect(chatTab).toHaveAttribute("aria-selected", "false");
    expect(
      within(screen.getByRole("region", { name: "Changes" })).getByText(
        "C:\\work\\project",
      ),
    ).toBeInTheDocument();

    await user.click(chatTab);

    expect(changesTab).toHaveAttribute("aria-selected", "false");
    expect(
      screen.queryByRole("region", { name: "Diff for src/a.ts" }),
    ).toBeNull();
    expect(screen.getByLabelText("Message the agent")).toBeInTheDocument();
  });
});

function sizeInputDisabled(input: HTMLElement): boolean {
  return (input as HTMLTextAreaElement).disabled;
}
