import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, describe, expect, it } from "vitest";

import { makeThreadDetail, renderWithProviders } from "../test/utils";
import { ChangesView } from "./ChangesView";

const DIFF_A = [
  "diff --git a/src/a.ts b/src/a.ts",
  "index 1111111..2222222 100644",
  "--- a/src/a.ts",
  "+++ b/src/a.ts",
  "@@ -1,3 +1,4 @@",
  " const a = 1;",
  "-const b = 2;",
  "+const b = 3;",
  "+const c = 4;",
  " export { a };",
].join("\n");

const DIFF_B = [
  "diff --git a/src/b.ts b/src/b.ts",
  "--- a/src/b.ts",
  "+++ b/src/b.ts",
  "@@ -1 +1 @@",
  "-old",
  "+new",
].join("\n");

const server = setupServer();

beforeAll(() => server.listen());
afterEach(() => server.resetHandlers());
afterAll(() => server.close());

function gitDiffResponse(overrides: Record<string, unknown> = {}) {
  return {
    is_git_repo: true,
    diff: "",
    untracked_files: [],
    untracked_previews: {},
    untracked_skipped: {},
    truncated: false,
    ...overrides,
  };
}

describe("ChangesView", () => {
  it("renders per-file diffs, side-by-side mode, untracked previews, and worktree info", async () => {
    const user = userEvent.setup();
    let calls = 0;

    server.use(
      http.get("*/api/threads/t1/diff", () => {
        calls += 1;
        return HttpResponse.json(
          calls === 1
            ? gitDiffResponse({
                diff: DIFF_A,
                untracked_files: ["notes.txt", "ignored.bin"],
                untracked_previews: { "notes.txt": "note preview body" },
                untracked_skipped: {
                  "ignored.bin": "Binary or oversized file skipped.",
                },
              })
            : gitDiffResponse({ diff: DIFF_B }),
        );
      }),
    );

    renderWithProviders(
      <ChangesView
        thread={makeThreadDetail({
          workspace: "C:\\worktrees\\wt-1",
          workspace_mode: "worktree",
          worktree_path: "C:\\worktrees\\wt-1",
          worktree_branch: "3pin/thread-t1",
          worktree_base_commit: "abcdef1234567890",
          source_workspace: "C:\\work\\project",
        })}
      />,
    );

    const fileA = await screen.findByRole("region", {
      name: "Diff for src/a.ts",
    });
    expect(within(fileA).getByText("+2")).toBeInTheDocument();
    expect(within(fileA).getByText("-1")).toBeInTheDocument();
    expect(within(fileA).getByText("@@ -1,3 +1,4 @@")).toBeInTheDocument();
    expect(
      within(fileA).getByRole("group", {
        name: "Unified diff for src/a.ts",
      }),
    ).toBeInTheDocument();
    expect(within(fileA).getByText("const b = 2;")).toBeInTheDocument();
    expect(within(fileA).getByText("const c = 4;")).toBeInTheDocument();

    expect(screen.getAllByText("C:\\worktrees\\wt-1").length).toBeGreaterThanOrEqual(
      2,
    );
    expect(screen.getByText("3pin/thread-t1")).toBeInTheDocument();
    expect(screen.getByText("abcdef1234")).toBeInTheDocument();
    expect(screen.getByText("C:\\work\\project")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Side-by-side" }));
    const table = within(fileA).getByRole("table", {
      name: "Side-by-side diff for src/a.ts",
    });
    expect(within(table).getByText("const b = 2;")).toBeInTheDocument();
    expect(within(table).getByText("const b = 3;")).toBeInTheDocument();
    expect(within(table).getByText("const c = 4;")).toBeInTheDocument();

    await user.click(screen.getByText("notes.txt"));
    expect(screen.getByText("notes.txt").closest("details")).toHaveAttribute(
      "open",
    );
    expect(screen.getByText("note preview body")).toBeInTheDocument();
    expect(
      screen.getByText("Binary or oversized file skipped."),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Refresh" }));
    await waitFor(() => {
      expect(calls).toBe(2);
    });
    expect(
      await screen.findByRole("region", { name: "Diff for src/b.ts" }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("region", { name: "Diff for src/a.ts" }),
    ).toBeNull();
  });

  it("shows a not-a-git-repository message", async () => {
    server.use(
      http.get("*/api/threads/t1/diff", () =>
        HttpResponse.json(
          gitDiffResponse({
            is_git_repo: false,
            diff: DIFF_A,
          }),
        ),
      ),
    );

    renderWithProviders(<ChangesView thread={makeThreadDetail()} />);

    expect(
      await screen.findByText("This project folder is not a git repository."),
    ).toBeInTheDocument();
    expect(screen.queryByText("Tracked changes")).toBeNull();
    expect(screen.getByRole("button", { name: "Refresh" })).toBeEnabled();
  });

  it("shows truncated and empty states, and retries after an error", async () => {
    const user = userEvent.setup();
    let calls = 0;

    server.use(
      http.get("*/api/threads/t1/diff", () => {
        calls += 1;
        if (calls === 1) {
          return HttpResponse.json({ detail: "Git failed." }, { status: 500 });
        }
        return HttpResponse.json(gitDiffResponse({ truncated: true }));
      }),
    );

    renderWithProviders(<ChangesView thread={makeThreadDetail()} />);

    expect(await screen.findByRole("alert")).toHaveTextContent("Git failed.");
    await user.click(screen.getByRole("button", { name: "Retry" }));

    expect(
      await screen.findByText(
        "Diff output was truncated because it exceeded the display limit.",
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByText("No tracked changes in the working tree."),
    ).toBeInTheDocument();
    expect(screen.getByText("No untracked files.")).toBeInTheDocument();
    await waitFor(() => {
      expect(calls).toBe(2);
    });
  });
});
