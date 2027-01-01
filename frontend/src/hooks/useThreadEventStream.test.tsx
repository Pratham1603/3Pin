import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useThreadEventStream } from "./useThreadEventStream";
import { FakeEventSource, makeEvent } from "../test/utils";

beforeEach(() => {
  FakeEventSource.instances = [];
  vi.stubGlobal("EventSource", FakeEventSource);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("useThreadEventStream", () => {
  it("connects for the active run, filters, dedupes, and closes on DONE", () => {
    const onDone = vi.fn();
    const onError = vi.fn();
    const { result, rerender } = renderHook(
      (props: { threadId: string | null; runId: string | null }) =>
        useThreadEventStream({ ...props, onDone, onError }),
      { initialProps: { threadId: "t1", runId: null as string | null } },
    );

    expect(FakeEventSource.instances).toHaveLength(0);
    expect(result.current).toEqual([]);

    rerender({ threadId: "t1", runId: "r1" });
    const source = FakeEventSource.instances[0];
    expect(source?.url).toBe("/api/threads/t1/events/stream");

    act(() => {
      source?.emitAgent(makeEvent({ id: "e1:1", run_id: "old-run", text: "skip" }));
      source?.emitAgent(makeEvent({ id: "e1:2", run_id: "r1", text: "first" }));
      source?.emitAgent(makeEvent({ id: "e1:2", run_id: "r1", text: "dupe" }));
    });
    expect(result.current.map((event) => event.text)).toEqual(["first"]);

    act(() => {
      source?.emitAgent(makeEvent({ id: "e1:3", run_id: "r1", type: "done" }));
    });
    expect(onDone).toHaveBeenCalledTimes(1);
    expect(onDone).toHaveBeenCalledWith(
      expect.objectContaining({ type: "done" }),
    );
    expect(source?.close).toHaveBeenCalled();

    act(() => {
      source?.emit("error", new Event("error"));
    });
    expect(onError).not.toHaveBeenCalled();
  });

  it("reports stream errors once and resets when the run changes", () => {
    const onDone = vi.fn();
    const onError = vi.fn();
    const { result, rerender, unmount } = renderHook(
      (props: { runId: string | null }) =>
        useThreadEventStream({
          threadId: "t1",
          runId: props.runId,
          onDone,
          onError,
        }),
      { initialProps: { runId: "r1" as string | null } },
    );

    const first = FakeEventSource.instances[0];
    act(() => {
      first?.emitAgent(makeEvent({ id: "e1:1", run_id: "r1", text: "one" }));
      first?.emit("error", new Event("error"));
      first?.emit("error", new Event("error"));
    });
    expect(result.current).toHaveLength(1);
    expect(onError).toHaveBeenCalledTimes(1);
    expect(onError).toHaveBeenCalledWith("Live updates disconnected. Reconnecting…");

    rerender({ runId: "r2" });
    expect(first?.close).toHaveBeenCalled();
    expect(result.current).toEqual([]);
    const second = FakeEventSource.instances[1];
    expect(second?.url).toBe("/api/threads/t1/events/stream");

    act(() => {
      second?.emitAgent(makeEvent({ id: "e2:1", run_id: "r2", text: "two" }));
    });
    expect(result.current.map((event) => event.text)).toEqual(["two"]);

    unmount();
    expect(second?.close).toHaveBeenCalled();
  });
});
