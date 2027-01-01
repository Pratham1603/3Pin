import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { createMemoryRouter } from "react-router-dom";
import { afterAll, afterEach, beforeAll, describe, expect, it } from "vitest";

import { App } from "./App";
import { appRoutes } from "./router";
import { makeAgent, makeThread, makeThreadDetail } from "./test/utils";

const CONFIG_PAYLOAD = {
  configured: true,
  allowed_workspace_roots: ["C:\\sandbox"],
  worktree_root: null,
  broad_root_warnings: [],
};

const HEALTHY = {
  status: "ok",
  storage: "ok",
  storage_backend: "sqlite",
};

const server = setupServer(
  http.get("*/api/config", () => HttpResponse.json(CONFIG_PAYLOAD)),
  http.get("*/health", () => HttpResponse.json(HEALTHY)),
  http.get("*/api/agents", () => HttpResponse.json([makeAgent()])),
  http.get("*/api/threads", () => HttpResponse.json([])),
);

beforeAll(() => server.listen());
afterEach(() => {
  server.resetHandlers();
  window.localStorage.clear();
  document.documentElement.dataset.theme = "light";
});
afterAll(() => server.close());

function renderAt(path: string, bootstrapError: string | null = null) {
  const router = createMemoryRouter(appRoutes, { initialEntries: [path] });
  return render(<App router={router} bootstrapError={bootstrapError} />);
}

describe("app shell", () => {
  it("renders navigation, health indicator, and the setup route", async () => {
    renderAt("/setup");

    expect(await screen.findByRole("heading", { name: "Setup" })).toBeVisible();
    expect(
      screen.getByRole("navigation", { name: "Primary" }),
    ).toBeInTheDocument();
    expect(
      await screen.findByText("API ok · storage ok"),
    ).toBeInTheDocument();
    expect(await screen.findByText("C:\\sandbox")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Threads" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Runs" })).toBeInTheDocument();
  });

  it("navigates between routes", async () => {
    const user = userEvent.setup();
    renderAt("/");

    expect(
      await screen.findByRole("heading", { name: "Threads" }),
    ).toBeVisible();
    await user.click(screen.getByRole("link", { name: "Runs" }));
    expect(
      await screen.findByRole("heading", { name: "Runs" }),
    ).toBeVisible();
  });

  it("shows a not-found page for unknown routes", async () => {
    renderAt("/missing-page");
    expect(
      await screen.findByRole("heading", { name: "Page not found" }),
    ).toBeVisible();
  });

  it("shows the threads empty state", async () => {
    renderAt("/");
    expect(
      await screen.findByRole("heading", { name: "Threads" }),
    ).toBeVisible();
    expect(
      await screen.findByRole("heading", { name: "No threads yet" }),
    ).toBeVisible();
  });

  it("opens a thread from the sidebar", async () => {
    const user = userEvent.setup();
    const thread = makeThread({ id: "t1", title: "Thread one" });
    server.use(
      http.get("*/api/threads", () => HttpResponse.json([thread])),
      http.get("*/api/threads/t1", () =>
        HttpResponse.json(makeThreadDetail({ id: "t1", title: "Thread one" })),
      ),
    );
    renderAt("/");

    const link = await screen.findByRole("link", { name: /Thread one/ });
    await user.click(link);
    expect(
      await screen.findByRole("heading", { name: "Thread one" }),
    ).toBeVisible();
    expect(
      screen.getByText("Send a message below to start the agent."),
    ).toBeInTheDocument();
  });

  it("shows a thread-not-found page for a missing thread", async () => {
    server.use(
      http.get("*/api/threads/missing", () =>
        HttpResponse.json({ detail: "Thread not found: missing" }, { status: 404 }),
      ),
    );
    renderAt("/threads/missing");
    expect(
      await screen.findByRole("heading", { name: "Thread not found" }),
    ).toBeVisible();
    expect(
      screen.getByRole("link", { name: "Back to threads" }),
    ).toBeInTheDocument();
  });

  it("toggles the theme and persists the choice", async () => {
    const user = userEvent.setup();
    renderAt("/");

    const toggle = await screen.findByRole("button", {
      name: "Switch to dark theme",
    });
    await user.click(toggle);

    expect(document.documentElement.dataset.theme).toBe("dark");
    expect(window.localStorage.getItem("three_pin_theme")).toBe("dark");
    expect(
      screen.getByRole("button", { name: "Switch to light theme" }),
    ).toBeInTheDocument();
  });

  it("shows an unavailable state when health fails", async () => {
    server.use(
      http.get("*/health", () => HttpResponse.error(), { once: true }),
    );
    renderAt("/");

    const indicator = await screen.findByTestId("health-indicator");
    await waitFor(() => {
      expect(within(indicator).getByText("API unavailable")).toBeVisible();
    });
  });
});

describe("authentication gate", () => {
  it("shows the connect screen on 401 and exchanges a pasted token for a cookie", async () => {
    const user = userEvent.setup();
    let authenticated = false;
    server.use(
      http.get("*/api/config", () => {
        if (!authenticated) {
          return HttpResponse.json(
            { detail: "Missing or invalid credentials." },
            { status: 401 },
          );
        }
        return HttpResponse.json(CONFIG_PAYLOAD);
      }),
      http.post("*/api/session", async ({ request }) => {
        if (request.headers.get("authorization") !== "Bearer test-token") {
          return HttpResponse.json({ detail: "Invalid." }, { status: 401 });
        }
        authenticated = true;
        return HttpResponse.json({ authenticated: true });
      }),
    );

    renderAt("/");

    expect(
      await screen.findByRole("heading", { name: "Connect to 3PIN" }),
    ).toBeVisible();
    await user.type(screen.getByLabelText("API token"), "wrong-token");
    await user.click(screen.getByRole("button", { name: "Connect" }));
    expect(
      await screen.findByText(/Authentication failed/),
    ).toBeInTheDocument();
    expect(authenticated).toBe(false);

    await user.clear(screen.getByLabelText("API token"));
    await user.type(screen.getByLabelText("API token"), "test-token");
    await user.click(screen.getByRole("button", { name: "Connect" }));

    expect(
      await screen.findByRole("heading", { name: "Threads" }),
    ).toBeVisible();
    expect(window.localStorage.getItem("api-token")).toBeNull();
    expect(window.localStorage.getItem("three_pin_api_token")).toBeNull();
  });

  it("shows bootstrap errors on the connect screen", async () => {
    server.use(
      http.get("*/api/config", () =>
        HttpResponse.json({ detail: "Missing or invalid credentials." }, { status: 401 }),
      ),
    );
    renderAt("/", "Missing or invalid bootstrap code.");
    expect(
      await screen.findByText(
        "Bootstrap failed: Missing or invalid bootstrap code.",
      ),
    ).toBeInTheDocument();
  });
});
