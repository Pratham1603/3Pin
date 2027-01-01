import type { AgentEvent, TokenUsage } from "../api/types";

export type ToolState = "running" | "ok" | "error" | "declined";
export type CaptionKind = "status" | "usage" | "resume" | "permission";

export interface TextBlock {
  kind: "text";
  key: string;
  text: string;
}

export interface ThoughtBlock {
  kind: "thought";
  key: string;
  text: string;
}

export interface CaptionBlock {
  kind: "caption";
  key: string;
  text: string;
  captionKind: CaptionKind;
}

export interface ToolBlock {
  kind: "tool";
  key: string;
  toolCallId: string | null;
  toolName: string;
  title: string | null;
  output: string | null;
  state: ToolState;
}

export interface ErrorBlock {
  kind: "error";
  key: string;
  text: string;
}

export type LiveBlock =
  | TextBlock
  | ThoughtBlock
  | CaptionBlock
  | ToolBlock
  | ErrorBlock;

function eventKey(event: AgentEvent, index: number): string {
  return event.id ?? `${event.run_id}:${index}`;
}

function toolCallIdOf(event: AgentEvent): string | null {
  const raw = event.metadata?.tool_call_id;
  return typeof raw === "string" && raw ? raw : null;
}

function captionKindOf(event: AgentEvent): CaptionKind {
  if (event.metadata?.kind === "usage") {
    return "usage";
  }
  const text = event.text ?? "";
  if (
    text.startsWith("Resumed ") ||
    text.startsWith("Could not resume ")
  ) {
    return "resume";
  }
  return "status";
}

function permissionCaption(event: AgentEvent): string {
  const rawPermission = event.metadata?.permission;
  const permission =
    rawPermission !== null && typeof rawPermission === "object"
      ? (rawPermission as Record<string, unknown>)
      : {};
  const kind =
    typeof permission.tool_kind === "string" && permission.tool_kind
      ? permission.tool_kind
      : "tool";
  const title =
    (typeof permission.title === "string" && permission.title) ||
    event.tool_name ||
    event.text ||
    "Action";
  return `Permission requested (${kind}): ${title}`;
}

function applyToolEnd(
  blocks: LiveBlock[],
  event: AgentEvent,
  key: string,
): void {
  const toolCallId = toolCallIdOf(event);
  const toolName = event.tool_name || event.text || "tool";
  const denied = event.metadata?.denied === true;
  const state: ToolState = denied
    ? "declined"
    : event.is_error
      ? "error"
      : "ok";

  let matchIndex = -1;
  if (toolCallId) {
    for (let i = blocks.length - 1; i >= 0; i -= 1) {
      const block = blocks[i];
      if (
        block?.kind === "tool" &&
        block.toolCallId === toolCallId &&
        block.state === "running"
      ) {
        matchIndex = i;
        break;
      }
    }
  }
  if (matchIndex < 0) {
    for (let i = blocks.length - 1; i >= 0; i -= 1) {
      const block = blocks[i];
      if (
        block?.kind === "tool" &&
        block.state === "running" &&
        !toolCallId &&
        block.toolName === toolName
      ) {
        matchIndex = i;
        break;
      }
    }
  }
  if (matchIndex < 0) {
    for (let i = blocks.length - 1; i >= 0; i -= 1) {
      const block = blocks[i];
      if (block?.kind === "tool" && block.state === "running") {
        matchIndex = i;
        break;
      }
    }
  }

  const output = event.tool_output ?? null;
  if (matchIndex >= 0) {
    const existing = blocks[matchIndex];
    if (existing?.kind === "tool") {
      blocks[matchIndex] = {
        ...existing,
        toolCallId: existing.toolCallId ?? toolCallId,
        output,
        state,
      };
      return;
    }
  }
  blocks.push({
    kind: "tool",
    key,
    toolCallId,
    toolName,
    title: event.text ?? null,
    output,
    state,
  });
}

export function buildLiveBlocks(events: AgentEvent[]): LiveBlock[] {
  const blocks: LiveBlock[] = [];
  let textBlock: TextBlock | null = null;
  let thoughtBlock: ThoughtBlock | null = null;

  const flushText = () => {
    if (textBlock) {
      blocks.push(textBlock);
      textBlock = null;
    }
  };
  const flushThought = () => {
    if (thoughtBlock) {
      blocks.push(thoughtBlock);
      thoughtBlock = null;
    }
  };
  const flushOpen = () => {
    flushText();
    flushThought();
  };

  events.forEach((event, index) => {
    const key = eventKey(event, index);
    switch (event.type) {
      case "text": {
        const text = event.text ?? "";
        if (!text) {
          return;
        }
        flushThought();
        if (textBlock) {
          textBlock = { ...textBlock, text: textBlock.text + text };
        } else {
          textBlock = { kind: "text", key, text };
        }
        return;
      }
      case "thought": {
        const text = event.text ?? "";
        if (!text) {
          return;
        }
        flushText();
        if (thoughtBlock) {
          thoughtBlock = { ...thoughtBlock, text: thoughtBlock.text + text };
        } else {
          thoughtBlock = { kind: "thought", key, text };
        }
        return;
      }
      case "status": {
        flushOpen();
        blocks.push({
          kind: "caption",
          key,
          text: event.text || "Working…",
          captionKind: captionKindOf(event),
        });
        return;
      }
      case "permission_request": {
        flushOpen();
        blocks.push({
          kind: "caption",
          key,
          text: permissionCaption(event),
          captionKind: "permission",
        });
        return;
      }
      case "tool_start": {
        flushOpen();
        blocks.push({
          kind: "tool",
          key,
          toolCallId: toolCallIdOf(event),
          toolName: event.tool_name || event.text || "tool",
          title: event.text ?? null,
          output: null,
          state: "running",
        });
        return;
      }
      case "tool_end": {
        flushOpen();
        applyToolEnd(blocks, event, key);
        return;
      }
      case "error": {
        flushOpen();
        blocks.push({
          kind: "error",
          key,
          text: event.text || "Agent reported an error.",
        });
        return;
      }
      case "done":
        return;
    }
  });

  flushOpen();
  return blocks;
}

function numericField(
  record: Record<string, unknown>,
  snake: string,
  camel: string,
): number | null {
  const value = record[snake] ?? record[camel];
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

export function extractTokenUsage(events: AgentEvent[]): TokenUsage | null {
  for (let i = events.length - 1; i >= 0; i -= 1) {
    const event = events[i];
    if (!event || event.type !== "done") {
      continue;
    }
    const rawUsage = event.metadata?.usage;
    if (rawUsage === null || typeof rawUsage !== "object") {
      continue;
    }
    const record = rawUsage as Record<string, unknown>;
    const input = numericField(record, "input_tokens", "inputTokens") ?? 0;
    const output = numericField(record, "output_tokens", "outputTokens") ?? 0;
    const rawTotal = numericField(record, "total_tokens", "totalTokens");
    const total = rawTotal && rawTotal > 0 ? rawTotal : input + output;
    const thought = numericField(record, "thought_tokens", "thoughtTokens");
    const cachedRead = numericField(
      record,
      "cached_read_tokens",
      "cachedReadTokens",
    );
    const cachedWrite = numericField(
      record,
      "cached_write_tokens",
      "cachedWriteTokens",
    );
    if (
      input === 0 &&
      output === 0 &&
      total === 0 &&
      !thought &&
      !cachedRead &&
      !cachedWrite
    ) {
      continue;
    }
    const usage: TokenUsage = {
      input_tokens: input,
      output_tokens: output,
      total_tokens: total,
    };
    if (thought !== null) {
      usage.thought_tokens = thought;
    }
    if (cachedRead !== null) {
      usage.cached_read_tokens = cachedRead;
    }
    if (cachedWrite !== null) {
      usage.cached_write_tokens = cachedWrite;
    }
    return usage;
  }
  return null;
}

function formatNumber(value: number): string {
  return value.toLocaleString("en-US");
}

export function formatTokenUsage(usage: TokenUsage): string {
  const total =
    usage.total_tokens > 0
      ? usage.total_tokens
      : usage.input_tokens + usage.output_tokens;
  const parts = [
    `${formatNumber(usage.input_tokens)} in`,
    `${formatNumber(usage.output_tokens)} out`,
  ];
  if (usage.thought_tokens) {
    parts.push(`${formatNumber(usage.thought_tokens)} thought`);
  }
  if (usage.cached_read_tokens) {
    parts.push(`${formatNumber(usage.cached_read_tokens)} cached`);
  }
  return `Token usage: ${formatNumber(total)} total (${parts.join(" · ")})`;
}
