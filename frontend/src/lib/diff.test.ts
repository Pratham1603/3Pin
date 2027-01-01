import { describe, expect, it } from "vitest";

import { buildSideBySideRows, parseUnifiedDiff } from "./diff";

const SAMPLE_DIFF = [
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
  "diff --git a/README.md b/README.md",
  "new file mode 100644",
  "--- /dev/null",
  "+++ b/README.md",
  "@@ -0,0 +1,2 @@",
  "+# Title",
  "+Body",
].join("\n");

describe("parseUnifiedDiff", () => {
  it("parses files, hunks, line numbers, and additions/deletions", () => {
    const files = parseUnifiedDiff(SAMPLE_DIFF);
    expect(files).toHaveLength(2);

    const first = files[0];
    expect(first?.path).toBe("src/a.ts");
    expect(first?.additions).toBe(2);
    expect(first?.deletions).toBe(1);
    expect(first?.hunks).toHaveLength(1);
    expect(first?.hunks[0]?.lines).toEqual([
      {
        kind: "context",
        text: "const a = 1;",
        oldNumber: 1,
        newNumber: 1,
      },
      {
        kind: "delete",
        text: "const b = 2;",
        oldNumber: 2,
        newNumber: null,
      },
      {
        kind: "add",
        text: "const b = 3;",
        oldNumber: null,
        newNumber: 2,
      },
      {
        kind: "add",
        text: "const c = 4;",
        oldNumber: null,
        newNumber: 3,
      },
      {
        kind: "context",
        text: "export { a };",
        oldNumber: 3,
        newNumber: 4,
      },
    ]);

    const second = files[1];
    expect(second?.path).toBe("README.md");
    expect(second?.oldPath).toBe("/dev/null");
    expect(second?.newPath).toBe("README.md");
    expect(second?.additions).toBe(2);
    expect(second?.deletions).toBe(0);
  });

  it("keeps no-newline metadata and binary notices", () => {
    const files = parseUnifiedDiff(
      [
        "diff --git a/file.txt b/file.txt",
        "--- a/file.txt",
        "+++ b/file.txt",
        "@@ -1 +1 @@",
        "-old",
        "+new",
        "\\ No newline at end of file",
        "diff --git a/logo.png b/logo.png",
        "Binary files a/logo.png and b/logo.png differ",
      ].join("\n"),
    );

    expect(files).toHaveLength(2);
    expect(files[0]?.hunks[0]?.lines.at(-1)).toMatchObject({
      kind: "meta",
      text: "\\ No newline at end of file",
    });
    expect(files[1]?.isBinary).toBe(true);
    expect(files[1]?.metaLines).toContain(
      "Binary files a/logo.png and b/logo.png differ",
    );
  });

  it("handles empty input and fallback marker-only diffs", () => {
    expect(parseUnifiedDiff("")).toEqual([]);
    const files = parseUnifiedDiff(
      [
        "--- a/one.txt",
        "+++ b/one.txt",
        "@@ -1,1 +1,1 @@",
        "-before",
        "+after",
        "--- a/two.txt",
        "+++ b/two.txt",
        "@@ -1,1 +1,1 @@",
        "-left",
        "+right",
      ].join("\n"),
    );
    expect(files.map((file) => file.path)).toEqual(["one.txt", "two.txt"]);
  });
});

describe("buildSideBySideRows", () => {
  it("pairs delete and add lines and keeps context rows", () => {
    const files = parseUnifiedDiff(SAMPLE_DIFF);
    const rows = buildSideBySideRows(files[0]?.hunks[0]?.lines ?? []);

    expect(rows).toHaveLength(4);
    expect(rows[0]?.left?.text).toBe("const a = 1;");
    expect(rows[0]?.right?.text).toBe("const a = 1;");
    expect(rows[1]?.left?.text).toBe("const b = 2;");
    expect(rows[1]?.right?.text).toBe("const b = 3;");
    expect(rows[2]?.left).toBeNull();
    expect(rows[2]?.right?.text).toBe("const c = 4;");
    expect(rows[3]?.left?.text).toBe("export { a };");
  });
});
