import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, describe, expect, it } from "vitest";

import {
  makePendingApproval,
  makeThread,
  renderWithProviders,
} from "../test/utils";
import { ApprovalCard } from "./ApprovalCard";

const server = setupServer();

beforeAll(() => server.listen());
afterEach(() => server.resetHandlers());
afterAll(() => server.close());

describe("ApprovalCard", () => {
  it("shows command details and submits one approve decision", async () => {
    const user = userEvent.setup();
    const approval = makePendingApproval({
      request_id: "req-command",
      tool_kind: "execute",
      title: "Run tests",
      summary: "npm test -- --runInBand",
      raw_details: {
        rawInput: { CommandLine: "npm test -- --runInBand" },
      },
    });
    let requestBody: unknown = null;
    let calls = 0;
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });

    server.use(
      http.post("*/api/threads/t1/approvals", async ({ request }) => {
        calls += 1;
        requestBody = await request.json();
        await gate;
        return HttpResponse.json(
          makeThread({
            status: "running",
            active_run_id: "r1",
            awaiting_approval: false,
            pending_approval: null,
          }),
        );
      }),
    );

    renderWithProviders(
      <ApprovalCard threadId="t1" approval={approval} />,
    );

    expect(
      screen.getByRole("heading", { name: "Approval required" }),
    ).toBeInTheDocument();
    expect(screen.getByText("execute")).toBeInTheDocument();
    expect(screen.getByText("Runs a command")).toBeInTheDocument();
    expect(screen.getByLabelText("Command")).toHaveTextContent(
      "npm test -- --runInBand",
    );
    expect(screen.queryByText(/always allow/i)).toBeNull();
    expect(screen.getByText("Raw details").closest("details")).not.toHaveAttribute(
      "open",
    );

    await user.click(screen.getByText("Raw details"));
    expect(screen.getByText("Raw details").closest("details")).toHaveAttribute(
      "open",
    );
    expect(
      within(screen.getByText("Raw details").closest("details") as HTMLElement)
        .getByText(/"CommandLine": "npm test -- --runInBand"/),
    ).toBeInTheDocument();

    const approve = screen.getByRole("button", { name: "Approve" });
    const decline = screen.getByRole("button", { name: "Decline" });
    await user.click(approve);

    await waitFor(() => {
      expect(calls).toBe(1);
    });
    expect(requestBody).toEqual({
      request_id: "req-command",
      decision: "approve",
    });
    expect(approve).toBeDisabled();
    expect(decline).toBeDisabled();
    expect(screen.getByText("Submitting decision...")).toBeInTheDocument();

    await act(async () => {
      release();
    });

    expect(await screen.findByText("Approved once.")).toBeInTheDocument();
    await waitFor(() => {
      expect(calls).toBe(1);
    });
  });

  it("shows edit previews and submits a one-time decline", async () => {
    const user = userEvent.setup();
    const diff = [
      "--- a/README.md",
      "+++ b/README.md",
      "@@ -1 +1 @@",
      "-old",
      "+new",
      "",
    ].join("\n");
    const approval = makePendingApproval({
      request_id: "req-edit",
      tool_kind: "edit",
      title: "Update README",
      summary: "README.md",
      file_paths: ["README.md"],
      raw_details: {
        rawInput: {
          filepath: "README.md",
          diff,
        },
      },
    });
    let requestBody: unknown = null;

    server.use(
      http.post("*/api/threads/t1/approvals", async ({ request }) => {
        requestBody = await request.json();
        return HttpResponse.json(
          makeThread({
            status: "running",
            active_run_id: "r1",
            awaiting_approval: false,
            pending_approval: null,
          }),
        );
      }),
    );

    renderWithProviders(
      <ApprovalCard threadId="t1" approval={approval} />,
    );

    expect(screen.getByText("Writes files")).toBeInTheDocument();
    expect(screen.getByLabelText("Edit preview").textContent).toBe(diff);
    expect(screen.getByLabelText("Action details")).toHaveTextContent(
      "README.md",
    );
    expect(screen.getAllByText("README.md").length).toBeGreaterThanOrEqual(2);

    const approve = screen.getByRole("button", { name: "Approve" });
    const decline = screen.getByRole("button", { name: "Decline" });
    await user.click(decline);

    expect(approve).toBeDisabled();
    expect(decline).toBeDisabled();
    expect(await screen.findByText("Declined.")).toBeInTheDocument();
    expect(requestBody).toEqual({
      request_id: "req-edit",
      decision: "decline",
    });
  });

  it("explains missing edit previews and reports failed decisions", async () => {
    const user = userEvent.setup();
    const approval = makePendingApproval({
      request_id: "req-empty-edit",
      tool_kind: "edit",
      title: "Edit note",
      summary: "notes.txt",
      file_paths: ["notes.txt"],
      raw_details: { rawInput: { filepath: "notes.txt" } },
    });

    server.use(
      http.post("*/api/threads/t1/approvals", () =>
        HttpResponse.json(
          { detail: "Approval request was already resolved." },
          { status: 409 },
        ),
      ),
    );

    renderWithProviders(
      <ApprovalCard threadId="t1" approval={approval} />,
    );

    expect(
      screen.getByText(
        "This edit request did not include content to preview.",
      ),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Approve" }));

    expect(
      await screen.findByText("Approval request was already resolved."),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Decision failed. Check the request state."),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Approve" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Decline" })).toBeDisabled();
  });
});
