import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, describe, expect, it } from "vitest";

import { consumeBootstrapFragment } from "./bootstrap";

const server = setupServer();

beforeAll(() => server.listen());
afterEach(() => {
  server.resetHandlers();
  window.history.replaceState(null, "", "/app/");
});
afterAll(() => server.close());

describe("consumeBootstrapFragment", () => {
  it("exchanges the fragment code in a JSON body and strips the fragment", async () => {
    let received: unknown = null;
    server.use(
      http.post("*/api/session", async ({ request }) => {
        received = await request.json();
        return HttpResponse.json({ authenticated: true });
      }),
    );
    window.history.replaceState(
      null,
      "",
      "/app/setup?tab=health#bootstrap=one-time-code",
    );

    const result = await consumeBootstrapFragment();

    expect(result).toEqual({ codeFound: true, error: null });
    expect(received).toEqual({ code: "one-time-code" });
    expect(window.location.hash).toBe("");
    expect(window.location.pathname).toBe("/app/setup");
    expect(window.location.search).toBe("?tab=health");
  });

  it("does nothing when no bootstrap fragment is present", async () => {
    window.history.replaceState(null, "", "/app/runs");
    await expect(consumeBootstrapFragment()).resolves.toEqual({
      codeFound: false,
      error: null,
    });
    expect(window.location.pathname).toBe("/app/runs");
  });

  it("returns an error and still strips the fragment when exchange fails", async () => {
    server.use(
      http.post("*/api/session", () =>
        HttpResponse.json(
          { detail: "Missing or invalid bootstrap code." },
          { status: 401 },
        ),
      ),
    );
    window.history.replaceState(null, "", "/app/#bootstrap=bad-code");

    const result = await consumeBootstrapFragment();

    expect(result.codeFound).toBe(true);
    expect(result.error).toContain("Missing or invalid bootstrap code");
    expect(window.location.hash).toBe("");
  });
});
