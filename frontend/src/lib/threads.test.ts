import { describe, expect, it } from "vitest";

import {
  filterThreads,
  groupThreadsByProject,
  mergeThreadIntoDetail,
  projectFolder,
  projectLabel,
} from "./threads";
import { makeMessage, makeThread, makeThreadDetail } from "../test/utils";

describe("thread project grouping", () => {
  it("uses source_workspace first and derives a folder label", () => {
    const thread = makeThread({
      workspace: "C:\\worktree\\t1",
      source_workspace: "C:\\work\\project",
    });
    expect(projectFolder(thread)).toBe("C:\\work\\project");
    expect(projectLabel("C:\\work\\project\\")).toBe("project");
    expect(projectLabel("/home/user/project/")).toBe("project");
  });

  it("groups threads by folder and preserves order", () => {
    const groups = groupThreadsByProject([
      makeThread({ id: "a", title: "A", source_workspace: "/one" }),
      makeThread({ id: "b", title: "B", source_workspace: "/two" }),
      makeThread({ id: "c", title: "C", source_workspace: "/one" }),
    ]);

    expect(groups.map((group) => group.label)).toEqual(["one", "two"]);
    expect(groups[0]?.threads.map((thread) => thread.id)).toEqual(["a", "c"]);
    expect(groups[1]?.threads.map((thread) => thread.id)).toEqual(["b"]);
  });

  it("filters threads by case-insensitive title search", () => {
    const threads = [
      makeThread({ id: "a", title: "Fix login" }),
      makeThread({ id: "b", title: "Write docs" }),
    ];
    expect(filterThreads(threads, "  LOGIN ")).toHaveLength(1);
    expect(filterThreads(threads, "docs")[0]?.id).toBe("b");
    expect(filterThreads(threads, "")).toBe(threads);
  });

  it("merges updated thread fields without dropping detail messages", () => {
    const detail = makeThreadDetail({
      title: "Old title",
      messages: [makeMessage()],
    });
    const merged = mergeThreadIntoDetail(
      detail,
      makeThread({ title: "New title", status: "idle" }),
    );
    expect(merged?.title).toBe("New title");
    expect(merged?.messages).toHaveLength(1);
    expect(mergeThreadIntoDetail(undefined, makeThread())).toBeUndefined();
  });
});
