import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import {
  afterAll,
  afterEach,
  beforeAll,
  describe,
  expect,
  it,
  vi,
} from "vitest";

import { ThreadSettings } from "./ThreadSettings";
import {
  makeAgent,
  makeThreadDetail,
  renderWithProviders,
} from "../test/utils";

const server = setupServer();

beforeAll(() => server.listen());
afterEach(() => server.resetHandlers());
afterAll(() => server.close());

describe("ThreadSettings", () => {
  it("updates the agent and clears the model", async () => {
    const user = userEvent.setup();
    let body: unknown = null;
    server.use(
      http.patch("*/api/threads/t1", async ({ request }) => {
        body = await request.json();
        return HttpResponse.json(
          makeThreadDetail({ agent: "opencode" }),
        );
      }),
    );

    renderWithProviders(
      <ThreadSettings
        thread={makeThreadDetail()}
        agents={[
          makeAgent(),
          makeAgent({ name: "opencode", display_name: "OpenCode" }),
        ]}
        isRunning={false}
      />,
    );

    await user.selectOptions(screen.getByLabelText("Agent"), "opencode");
    await waitFor(() => {
      expect(body).toEqual({
        agent: "opencode",
        settings: { model: null, timeout_seconds: 600, extra_args: [] },
      });
    });
  });

  it("saves a workspace change and keeps the draft on failure", async () => {
    const user = userEvent.setup();
    let body: unknown = null;
    server.use(
      http.patch("*/api/threads/t1", async ({ request }) => {
        body = await request.json();
        return HttpResponse.json(
          makeThreadDetail({ workspace: "C:\\work\\other" }),
        );
      }),
    );

    renderWithProviders(
      <ThreadSettings
        thread={makeThreadDetail()}
        agents={[makeAgent()]}
        isRunning={false}
      />,
    );

    const folder = screen.getByLabelText("Project folder");
    await user.clear(folder);
    await user.type(folder, "C:\\work\\other");
    await user.click(screen.getByRole("button", { name: "Save folder" }));
    await waitFor(() => {
      expect(body).toEqual({ workspace: "C:\\work\\other" });
    });

    server.use(
      http.patch("*/api/threads/t1", () =>
        HttpResponse.json({ detail: "Thread is locked." }, { status: 409 }),
      ),
    );
    await user.clear(folder);
    await user.type(folder, "C:\\work\\blocked");
    await user.click(screen.getByRole("button", { name: "Save folder" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Thread is locked.",
    );
    expect(folder).toHaveValue("C:\\work\\blocked");
  });

  it("loads and updates model choices when the agent supports them", async () => {
    const user = userEvent.setup();
    let body: unknown = null;
    const opencode = makeAgent({
      name: "opencode",
      display_name: "OpenCode",
      capabilities: {
        supports_approvals: true,
        supports_model_selection: true,
        supports_resume: true,
        supports_stop: true,
        supports_streaming: true,
      },
    });
    server.use(
      http.get("*/api/threads/t1/model-options", () =>
        HttpResponse.json([
          { value: "model-a", name: "Model A" },
          { value: "model-b", name: "Model B" },
        ]),
      ),
      http.patch("*/api/threads/t1", async ({ request }) => {
        body = await request.json();
        return HttpResponse.json(
          makeThreadDetail({
            agent: "opencode",
            settings: {
              model: "model-b",
              timeout_seconds: 600,
              extra_args: [],
            },
          }),
        );
      }),
    );

    renderWithProviders(
      <ThreadSettings
        thread={makeThreadDetail({ agent: "opencode" })}
        agents={[opencode]}
        isRunning={false}
      />,
    );

    const modelSelect = await screen.findByLabelText("Model");
    expect(modelSelect).toHaveValue("");
    await waitFor(() => {
      expect(screen.getByRole("option", { name: "Model B" })).toBeInTheDocument();
    });
    await user.selectOptions(modelSelect, "model-b");
    await waitFor(() => {
      expect(body).toEqual({
        settings: {
          model: "model-b",
          timeout_seconds: 600,
          extra_args: [],
        },
      });
    });
  });

  it("renders worktree notices and disabled controls", () => {
    renderWithProviders(
      <ThreadSettings
        thread={makeThreadDetail({
          workspace: "C:\\worktrees\\t1",
          source_workspace: "C:\\work\\project",
          workspace_mode: "worktree",
          worktree_branch: "3pin/t1",
        })}
        agents={[makeAgent()]}
        isRunning={false}
      />,
    );

    expect(screen.getByLabelText("Project folder")).toBeDisabled();
    expect(screen.getByRole("button", { name: "Save folder" })).toBeDisabled();
    expect(
      screen.getByText("Isolated worktree: C:\\worktrees\\t1 · 3pin/t1"),
    ).toBeInTheDocument();
  });

  it("starts a new conversation and shows a confirmation toast", async () => {
    const user = userEvent.setup();
    const onNewConversation = vi.fn();
    let called = false;
    server.use(
      http.post("*/api/threads/t1/new-conversation", () => {
        called = true;
        return HttpResponse.json(makeThreadDetail());
      }),
    );

    renderWithProviders(
      <ThreadSettings
        thread={makeThreadDetail()}
        agents={[makeAgent()]}
        isRunning={false}
        onNewConversation={onNewConversation}
      />,
    );

    await user.click(
      screen.getByRole("button", { name: "New conversation" }),
    );
    expect(await screen.findByText("Started a new conversation.")).toBeInTheDocument();
    expect(called).toBe(true);
    expect(onNewConversation).toHaveBeenCalledTimes(1);
  });
});
