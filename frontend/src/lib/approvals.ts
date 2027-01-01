import type { PendingApproval } from "../api/types";

export interface ApprovalSummary {
  toolKind: string;
  riskLabel: string;
  title: string;
  command: string | null;
  description: string | null;
  filePaths: string[];
  editPreview: string | null;
  isEdit: boolean;
  rawDetailsJson: string;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function nonEmptyString(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value : null;
}

function extractRawInput(
  rawDetails: Record<string, unknown>,
): Record<string, unknown> | null {
  const rawInput = rawDetails.rawInput ?? rawDetails.raw_input;
  return isRecord(rawInput) ? rawInput : null;
}

function extractCommand(
  rawDetails: Record<string, unknown>,
  rawInput: Record<string, unknown> | null,
): string | null {
  for (const source of [rawInput, rawDetails]) {
    if (!source) {
      continue;
    }
    for (const key of ["command", "CommandLine"]) {
      const value = nonEmptyString(source[key]);
      if (value) {
        return value;
      }
    }
  }
  return null;
}

function extractFilePaths(
  pending: PendingApproval,
  rawDetails: Record<string, unknown>,
  rawInput: Record<string, unknown> | null,
): string[] {
  const paths: string[] = [];
  const add = (value: unknown) => {
    if (typeof value === "string" && value && !paths.includes(value)) {
      paths.push(value);
    }
  };

  for (const path of pending.file_paths ?? []) {
    add(path);
  }
  if (rawInput) {
    for (const key of [
      "filePath",
      "filepath",
      "Path",
      "path",
      "file",
      "targetFile",
    ]) {
      add(rawInput[key]);
    }
    const files = rawInput.files;
    if (Array.isArray(files)) {
      for (const entry of files) {
        add(entry);
      }
    }
  }
  const content = rawDetails.content;
  if (Array.isArray(content)) {
    for (const item of content) {
      if (isRecord(item) && item.type === "diff") {
        add(item.path);
      }
    }
  }
  return paths;
}

function splitLines(text: string): string[] {
  if (text === "") {
    return [];
  }
  const lines = text.replace(/\r\n/g, "\n").split("\n");
  if (lines[lines.length - 1] === "") {
    lines.pop();
  }
  return lines;
}

function extractEditPreview(
  rawDetails: Record<string, unknown>,
  rawInput: Record<string, unknown> | null,
): string | null {
  const rawDiff = nonEmptyString(rawInput?.diff);
  if (rawDiff) {
    return rawDiff;
  }

  const content = rawDetails.content;
  if (!Array.isArray(content)) {
    return null;
  }

  const parts: string[] = [];
  for (const item of content) {
    if (!isRecord(item) || item.type !== "diff") {
      continue;
    }
    const oldText = item.oldText;
    const newText = item.newText;
    if (typeof oldText !== "string" || typeof newText !== "string") {
      continue;
    }
    const path = nonEmptyString(item.path);
    if (path) {
      parts.push(`--- ${path}\n+++ ${path}\n`);
    }
    parts.push(...splitLines(oldText).map((line) => `-${line}\n`));
    parts.push(...splitLines(newText).map((line) => `+${line}\n`));
  }
  return parts.length > 0 ? parts.join("") : null;
}

function riskLabelFor(toolKind: string): string {
  const kind = toolKind.trim().toLocaleLowerCase();
  if (kind === "execute") {
    return "Runs a command";
  }
  if (kind === "edit" || kind === "delete" || kind === "move") {
    return "Writes files";
  }
  if (kind === "read" || kind === "search" || kind === "fetch") {
    return "Reads";
  }
  return "Requests permission";
}

export function summarizeApproval(
  pending: PendingApproval,
): ApprovalSummary {
  const rawDetails = isRecord(pending.raw_details)
    ? pending.raw_details
    : {};
  const rawInput = extractRawInput(rawDetails);
  const toolKind = nonEmptyString(pending.tool_kind) ?? "tool";
  const title = nonEmptyString(pending.title) ?? "Tool action";
  const command = extractCommand(rawDetails, rawInput);
  const editPreview = extractEditPreview(rawDetails, rawInput);
  const summaryText = nonEmptyString(pending.summary);
  const description =
    summaryText &&
    summaryText.trim() !== title.trim() &&
    summaryText.trim() !== command?.trim()
      ? summaryText
      : null;

  return {
    toolKind,
    riskLabel: riskLabelFor(toolKind),
    title,
    command,
    description,
    filePaths: extractFilePaths(pending, rawDetails, rawInput),
    editPreview,
    isEdit: toolKind.toLocaleLowerCase() === "edit",
    rawDetailsJson: JSON.stringify(rawDetails, null, 2),
  };
}
