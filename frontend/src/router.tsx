import { createBrowserRouter, type RouteObject } from "react-router-dom";

import { AppShell } from "./components/AppShell";
import { NotFoundPage, RunsPage, ThreadsPage } from "./pages/HomePage";
import { SetupPage } from "./pages/SetupPage";
import { ThreadPage } from "./pages/ThreadPage";

export const appRoutes: RouteObject[] = [
  {
    element: <AppShell />,
    children: [
      { index: true, element: <ThreadsPage /> },
      { path: "threads/:threadId", element: <ThreadPage /> },
      { path: "runs", element: <RunsPage /> },
      { path: "setup", element: <SetupPage /> },
      { path: "*", element: <NotFoundPage /> },
    ],
  },
];

export type AppRouter = ReturnType<typeof createBrowserRouter>;

export const defaultRouter = createBrowserRouter(appRoutes, {
  basename: "/app",
});
