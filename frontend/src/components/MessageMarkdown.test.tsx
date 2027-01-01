import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { MessageMarkdown } from "./MessageMarkdown";

describe("MessageMarkdown", () => {
  it("renders sanitized GitHub-flavored Markdown and highlighted code", () => {
    const { container } = render(
      <MessageMarkdown
        content={[
          "# Heading",
          "",
          "| A | B |",
          "| - | - |",
          "| 1 | 2 |",
          "",
          "```ts",
          "const answer = 42;",
          "```",
          "",
          "<script>alert('xss')</script>",
          "[bad](javascript:alert(1))",
        ].join("\n")}
      />,
    );

    expect(
      screen.getByRole("heading", { name: "Heading" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("table")).toBeInTheDocument();
    expect(screen.getByText("answer", { exact: false })).toBeInTheDocument();
    expect(container.querySelector(".hljs-keyword")).not.toBeNull();
    expect(container.querySelector("script")).toBeNull();
    expect(screen.queryByText(/xss/)).toBeNull();
    expect(container.querySelector('a[href^="javascript"]')).toBeNull();
  });
});
