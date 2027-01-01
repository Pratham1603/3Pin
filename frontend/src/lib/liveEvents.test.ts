import { describe, expect, it } from "vitest";

import {
  buildLiveBlocks,
  extractTokenUsage,
  formatTokenUsage,
} from "./liveEvents";
import { makeEvent } from "../test/utils";

describe("buildLiveBlocks", () => {
  it("folds streaming text and thought chunks into blocks", () => {
    const blocks = buildLiveBlocks([
      makeEvent({ id: "e1:1", type: "thought", text: "I should " }),
      makeEvent({ id: "e1:2", type: "thought", text: "check files." }),
      makeEvent({ id: "e1:3", type: "text", text: "Hello " }),
      makeEvent({ id: "e1:4", type: "text", text: "world." }),
    ]);

    expect(blocks).toHaveLength(2);
    expect(blocks[0]).toMatchObject({
      kind: "thought",
      text: "I should check files.",
    });
    expect(blocks[1]).toMatchObject({ kind: "text", text: "Hello world." });
  });

  it("classifies status and permission captions", () => {
    const blocks = buildLiveBlocks([
      makeEvent({
        id: "e1:1",
        type: "status",
        text: "Resumed prior agent context.",
      }),
      makeEvent({
        id: "e1:2",
        type: "status",
        text: "Context usage: 9000/200000 tokens",
        metadata: { kind: "usage" },
      }),
      makeEvent({
        id: "e1:3",
        type: "permission_request",
        text: null,
        tool_name: "bash",
        metadata: {
          permission: { tool_kind: "execute", title: "Run tests" },
        },
      }),
      makeEvent({
        id: "e1:4",
        type: "status",
        text: "Working…",
      }),
    ]);

    expect(blocks).toEqual([
      expect.objectContaining({
        kind: "caption",
        captionKind: "resume",
        text: "Resumed prior agent context.",
      }),
      expect.objectContaining({
        kind: "caption",
        captionKind: "usage",
        text: "Context usage: 9000/200000 tokens",
      }),
      expect.objectContaining({
        kind: "caption",
        captionKind: "permission",
        text: "Permission requested (execute): Run tests",
      }),
      expect.objectContaining({
        kind: "caption",
        captionKind: "status",
        text: "Working…",
      }),
    ]);
  });

  it("pairs tool start and end by tool_call_id and marks outcomes", () => {
    const blocks = buildLiveBlocks([
      makeEvent({
        id: "e1:1",
        type: "tool_start",
        tool_name: "read_file",
        text: "Read config",
        metadata: { tool_call_id: "call-1" },
      }),
      makeEvent({
        id: "e1:2",
        type: "tool_start",
        tool_name: "bash",
        metadata: { tool_call_id: "call-2" },
      }),
      makeEvent({
        id: "e1:3",
        type: "tool_end",
        tool_name: "read_file",
        tool_output: "contents",
        metadata: { tool_call_id: "call-1" },
      }),
      makeEvent({
        id: "e1:4",
        type: "tool_end",
        tool_name: "bash",
        tool_output: "denied",
        is_error: true,
        metadata: { tool_call_id: "call-2", denied: true },
      }),
      makeEvent({
        id: "e1:5",
        type: "tool_start",
        tool_name: "write_file",
        metadata: { tool_call_id: "call-3" },
      }),
      makeEvent({
        id: "e1:6",
        type: "tool_end",
        tool_name: "write_file",
        tool_output: "boom",
        is_error: true,
        metadata: { tool_call_id: "call-3" },
      }),
    ]);

    expect(blocks).toHaveLength(3);
    expect(blocks[0]).toMatchObject({
      kind: "tool",
      toolName: "read_file",
      title: "Read config",
      output: "contents",
      state: "ok",
    });
    expect(blocks[1]).toMatchObject({
      kind: "tool",
      toolName: "bash",
      output: "denied",
      state: "declined",
    });
    expect(blocks[2]).toMatchObject({
      kind: "tool",
      toolName: "write_file",
      output: "boom",
      state: "error",
    });
  });

  it("adds missing tool_end blocks and error blocks while ignoring done", () => {
    const blocks = buildLiveBlocks([
      makeEvent({
        id: "e1:1",
        type: "tool_end",
        tool_name: "bash",
        tool_output: "ok",
      }),
      makeEvent({
        id: "e1:2",
        type: "error",
        text: "Something failed",
        is_error: true,
      }),
      makeEvent({ id: "e1:3", type: "done" }),
    ]);

    expect(blocks).toEqual([
      expect.objectContaining({
        kind: "tool",
        toolName: "bash",
        output: "ok",
        state: "ok",
      }),
      expect.objectContaining({
        kind: "error",
        text: "Something failed",
      }),
    ]);
  });
});

describe("token usage helpers", () => {
  it("extracts ACP camelCase and snake_case usage from DONE metadata", () => {
    expect(
      extractTokenUsage([
        makeEvent({
          type: "done",
          metadata: {
            usage: {
              inputTokens: 10,
              outputTokens: 5,
              totalTokens: 16,
              thoughtTokens: 4,
              cachedReadTokens: 2,
            },
          },
        }),
      ]),
    ).toEqual({
      input_tokens: 10,
      output_tokens: 5,
      total_tokens: 16,
      thought_tokens: 4,
      cached_read_tokens: 2,
    });

    expect(
      extractTokenUsage([
        makeEvent({
          type: "done",
          metadata: {
            usage: { input_tokens: 3, output_tokens: 4 },
          },
        }),
      ]),
    ).toEqual({
      input_tokens: 3,
      output_tokens: 4,
      total_tokens: 7,
    });
  });

  it("returns null without usable usage data", () => {
    expect(extractTokenUsage([])).toBeNull();
    expect(
      extractTokenUsage([
        makeEvent({ type: "done", metadata: {} }),
        makeEvent({
          type: "done",
          metadata: { usage: { inputTokens: 0, outputTokens: 0 } },
        }),
      ]),
    ).toBeNull();
  });

  it("formats token usage captions", () => {
    expect(
      formatTokenUsage({
        input_tokens: 1200,
        output_tokens: 300,
        total_tokens: 1500,
        thought_tokens: 25,
        cached_read_tokens: 50,
      }),
    ).toBe(
      "Token usage: 1,500 total (1,200 in · 300 out · 25 thought · 50 cached)",
    );
  });
});
