import { describe, expect, it } from "vitest";

import { summarizeApproval } from "./approvals";
import { makePendingApproval } from "../test/utils";

describe("summarizeApproval", () => {
  it("labels execute requests as commands and extracts full commands", () => {
    const summary = summarizeApproval(
      makePendingApproval({
        tool_kind: "execute",
        title: "Run tests",
        summary: "Get-ChildItem -Force",
        raw_details: {
          rawInput: {
            CommandLine: "Get-ChildItem -Force",
          },
        },
      }),
    );

    expect(summary.riskLabel).toBe("Runs a command");
    expect(summary.toolKind).toBe("execute");
    expect(summary.command).toBe("Get-ChildItem -Force");
    expect(summary.description).toBeNull();
  });

  it("labels edit requests as writes and prefers captured unified diff previews", () => {
    const rawDiff = "--- a/file.txt\n+++ b/file.txt\n@@ -0,0 +1 @@\n+hello\n";
    const summary = summarizeApproval(
      makePendingApproval({
        tool_kind: "edit",
        title: "Edit file",
        summary: "C:\\work\\file.txt",
        file_paths: ["C:\\work\\file.txt"],
        raw_details: {
          rawInput: {
            filepath: "C:\\work\\file.txt",
            diff: rawDiff,
          },
          content: [
            {
              type: "diff",
              path: "C:\\work\\file.txt",
              oldText: "",
              newText: "hello",
            },
          ],
        },
      }),
    );

    expect(summary.riskLabel).toBe("Writes files");
    expect(summary.isEdit).toBe(true);
    expect(summary.editPreview).toBe(rawDiff);
    expect(summary.filePaths).toEqual(["C:\\work\\file.txt"]);
  });

  it("builds edit previews from captured diff content when rawInput diff is absent", () => {
    const summary = summarizeApproval(
      makePendingApproval({
        tool_kind: "edit",
        title: "Edit file",
        raw_details: {
          content: [
            {
              type: "diff",
              path: "C:\\work\\note.txt",
              oldText: "old line\n",
              newText: "new line\nsecond line\n",
            },
          ],
        },
      }),
    );

    expect(summary.editPreview).toBe(
      "--- C:\\work\\note.txt\n+++ C:\\work\\note.txt\n-old line\n+new line\n+second line\n",
    );
  });

  it("explains edit requests without preview content and handles reads", () => {
    const editSummary = summarizeApproval(
      makePendingApproval({
        tool_kind: "edit",
        title: "Edit file",
        raw_details: {},
      }),
    );
    expect(editSummary.editPreview).toBeNull();
    expect(editSummary.isEdit).toBe(true);

    const readSummary = summarizeApproval(
      makePendingApproval({
        tool_kind: "read",
        title: "Read README",
        summary: "README.md",
        file_paths: ["README.md"],
      }),
    );
    expect(readSummary.riskLabel).toBe("Reads");
    expect(readSummary.description).toBe("README.md");
    expect(readSummary.filePaths).toEqual(["README.md"]);
  });

  it("maps captured write and read tool kinds without guessing", () => {
    for (const kind of ["edit", "delete", "move"]) {
      expect(
        summarizeApproval(makePendingApproval({ tool_kind: kind })).riskLabel,
      ).toBe("Writes files");
    }
    for (const kind of ["read", "search", "fetch"]) {
      expect(
        summarizeApproval(makePendingApproval({ tool_kind: kind })).riskLabel,
      ).toBe("Reads");
    }
    expect(
      summarizeApproval(
        makePendingApproval({
          tool_kind: "unknown",
          raw_details: { rawInput: { CommandLine: "npm test" } },
        }),
      ).riskLabel,
    ).toBe("Requests permission");
  });

  it("falls back to requiring approval and serializes raw details", () => {
    const summary = summarizeApproval(
      makePendingApproval({
        tool_kind: null,
        title: "Unknown action",
        raw_details: { nested: { ok: true } },
      }),
    );

    expect(summary.riskLabel).toBe("Requests permission");
    expect(summary.toolKind).toBe("tool");
    expect(JSON.parse(summary.rawDetailsJson)).toEqual({
      nested: { ok: true },
    });
  });
});
