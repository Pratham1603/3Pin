export type DiffLineKind = "context" | "add" | "delete" | "meta";

export interface DiffLine {
  kind: DiffLineKind;
  text: string;
  oldNumber: number | null;
  newNumber: number | null;
}

export interface DiffHunk {
  header: string;
  oldStart: number;
  newStart: number;
  lines: DiffLine[];
}

export interface DiffFile {
  path: string;
  oldPath: string;
  newPath: string;
  additions: number;
  deletions: number;
  hunks: DiffHunk[];
  metaLines: string[];
  isBinary: boolean;
}

export interface SideBySideRow {
  left: DiffLine | null;
  right: DiffLine | null;
}

function createFile(): DiffFile {
  return {
    path: "",
    oldPath: "",
    newPath: "",
    additions: 0,
    deletions: 0,
    hunks: [],
    metaLines: [],
    isBinary: false,
  };
}

function unquotePath(value: string): string {
  const trimmed = value.trim();
  if (trimmed.startsWith('"') && trimmed.endsWith('"') && trimmed.length >= 2) {
    return trimmed.slice(1, -1);
  }
  return trimmed;
}

function parseMarkerPath(raw: string, prefix: "a/" | "b/"): string {
  let path = raw.trim();
  const tabIndex = path.indexOf("\t");
  if (tabIndex >= 0) {
    path = path.slice(0, tabIndex);
  }
  path = unquotePath(path);
  if (path === "/dev/null") {
    return path;
  }
  if (path.startsWith(prefix)) {
    return path.slice(2);
  }
  return path;
}

function parseGitHeaderPaths(
  rest: string,
): { oldPath: string; newPath: string } | null {
  const match = /^(?:"?a\/)(.+?)(?:"?) (?:"?b\/)(.+?)(?:"?)$/.exec(rest);
  if (!match) {
    return null;
  }
  return {
    oldPath: unquotePath(match[1] ?? ""),
    newPath: unquotePath(match[2] ?? ""),
  };
}

function hunkCount(raw: string | undefined): number {
  return raw === undefined ? 1 : Number(raw);
}

export function parseUnifiedDiff(input: string): DiffFile[] {
  const files: DiffFile[] = [];
  if (!input) {
    return files;
  }

  const lines = input.replace(/\r\n/g, "\n").split("\n");
  if (lines[lines.length - 1] === "") {
    lines.pop();
  }

  let current: DiffFile | null = null;
  let hunk: DiffHunk | null = null;
  let remainingOld = 0;
  let remainingNew = 0;
  let oldLine = 0;
  let newLine = 0;
  let sawPlusMarker = false;

  function pushNewFile(): DiffFile {
    const file = createFile();
    files.push(file);
    return file;
  }

  for (const line of lines) {
    if (hunk && (remainingOld > 0 || remainingNew > 0 || line.startsWith("\\"))) {
      if (current === null) {
        current = pushNewFile();
      }
      const file = current;
      if (line.startsWith("\\")) {
        hunk.lines.push({
          kind: "meta",
          text: line,
          oldNumber: null,
          newNumber: null,
        });
        continue;
      }
      if (line.startsWith("+")) {
        hunk.lines.push({
          kind: "add",
          text: line.slice(1),
          oldNumber: null,
          newNumber: newLine,
        });
        newLine += 1;
        remainingNew -= 1;
        file.additions += 1;
        continue;
      }
      if (line.startsWith("-")) {
        hunk.lines.push({
          kind: "delete",
          text: line.slice(1),
          oldNumber: oldLine,
          newNumber: null,
        });
        oldLine += 1;
        remainingOld -= 1;
        file.deletions += 1;
        continue;
      }
      const text = line.startsWith(" ") ? line.slice(1) : line;
      hunk.lines.push({
        kind: "context",
        text,
        oldNumber: oldLine,
        newNumber: newLine,
      });
      oldLine += 1;
      newLine += 1;
      remainingOld -= 1;
      remainingNew -= 1;
      continue;
    }
    hunk = null;

    if (line.startsWith("diff --git ")) {
      const file = pushNewFile();
      current = file;
      hunk = null;
      remainingOld = 0;
      remainingNew = 0;
      sawPlusMarker = false;
      const paths = parseGitHeaderPaths(line.slice("diff --git ".length));
      if (paths) {
        file.oldPath = paths.oldPath;
        file.newPath = paths.newPath;
        file.path = paths.newPath !== "/dev/null" ? paths.newPath : paths.oldPath;
      }
      continue;
    }

    const hunkMatch =
      /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$/.exec(line);
    if (hunkMatch && current) {
      const oldStart = Number(hunkMatch[1]);
      const newStart = Number(hunkMatch[3]);
      hunk = {
        header: line,
        oldStart,
        newStart,
        lines: [],
      };
      current.hunks.push(hunk);
      oldLine = oldStart;
      newLine = newStart;
      remainingOld = hunkCount(hunkMatch[2]);
      remainingNew = hunkCount(hunkMatch[4]);
      continue;
    }

    if (line.startsWith("--- ")) {
      if (current === null || current.hunks.length > 0 || sawPlusMarker) {
        current = pushNewFile();
        hunk = null;
        remainingOld = 0;
        remainingNew = 0;
        sawPlusMarker = false;
      }
      const file = current;
      file.oldPath = parseMarkerPath(line.slice(4), "a/");
      if (!file.path) {
        file.path = file.oldPath;
      }
      continue;
    }

    if (line.startsWith("+++ ")) {
      if (current === null) {
        current = pushNewFile();
      }
      const file = current;
      file.newPath = parseMarkerPath(line.slice(4), "b/");
      if (file.newPath !== "/dev/null") {
        file.path = file.newPath;
      } else if (file.oldPath) {
        file.path = file.oldPath;
      }
      sawPlusMarker = true;
      continue;
    }

    if (line === "" && current === null) {
      continue;
    }

    if (current === null) {
      current = pushNewFile();
    }
    const file = current;
    if (
      line.startsWith("Binary files ") ||
      line.startsWith("GIT binary patch")
    ) {
      file.isBinary = true;
    }
    if (line) {
      file.metaLines.push(line);
    }
  }

  for (const file of files) {
    if (!file.path || file.path === "/dev/null") {
      if (file.newPath && file.newPath !== "/dev/null") {
        file.path = file.newPath;
      } else if (file.oldPath && file.oldPath !== "/dev/null") {
        file.path = file.oldPath;
      } else {
        file.path = "Unknown file";
      }
    }
  }

  return files;
}

export function buildSideBySideRows(lines: DiffLine[]): SideBySideRow[] {
  const rows: SideBySideRow[] = [];
  let index = 0;

  while (index < lines.length) {
    const line = lines[index];
    if (!line) {
      index += 1;
      continue;
    }
    if (line.kind === "meta") {
      rows.push({ left: line, right: null });
      index += 1;
      continue;
    }
    if (line.kind === "context") {
      rows.push({ left: line, right: line });
      index += 1;
      continue;
    }
    if (line.kind === "delete") {
      const deletes: DiffLine[] = [];
      const adds: DiffLine[] = [];
      while (index < lines.length && lines[index]?.kind === "delete") {
        const item = lines[index];
        if (item) {
          deletes.push(item);
        }
        index += 1;
      }
      while (index < lines.length && lines[index]?.kind === "add") {
        const item = lines[index];
        if (item) {
          adds.push(item);
        }
        index += 1;
      }
      const rowCount = Math.max(deletes.length, adds.length);
      for (let row = 0; row < rowCount; row += 1) {
        rows.push({
          left: deletes[row] ?? null,
          right: adds[row] ?? null,
        });
      }
      continue;
    }
    const adds: DiffLine[] = [];
    while (index < lines.length && lines[index]?.kind === "add") {
      const item = lines[index];
      if (item) {
        adds.push(item);
      }
      index += 1;
    }
    for (const add of adds) {
      rows.push({ left: null, right: add });
    }
  }

  return rows;
}
