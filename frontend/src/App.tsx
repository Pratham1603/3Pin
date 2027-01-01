import {
  QueryClient,
  QueryClientProvider,
  useQueryClient,
} from "@tanstack/react-query";
import { useState } from "react";
import { RouterProvider } from "react-router-dom";

import { isUnauthorized } from "./api/client";
import { queryKeys, useConfigQuery } from "./api/queries";
import { ConnectScreen } from "./components/ConnectScreen";
import { ToastProvider } from "./components/ToastProvider";
import type { AppRouter } from "./router";
import common from "./styles/common.module.css";

function LoadingScreen() {
  return (
    <main className={common.centerScreen}>
      <div className={common.card}>
        <p role="status">Starting 3PIN…</p>
      </div>
    </main>
  );
}

function ConfigGate({
  router,
  bootstrapError,
}: {
  router: AppRouter;
  bootstrapError: string | null;
}) {
  const config = useConfigQuery();
  const queryClient = useQueryClient();

  if (config.isPending) {
    return <LoadingScreen />;
  }
  if (config.isError && isUnauthorized(config.error)) {
    return <ConnectScreen bootstrapError={bootstrapError} />;
  }
  if (config.isError) {
    return (
      <main className={common.centerScreen}>
        <section
          className={`${common.card} ${common.connectCard}`}
          role="alert"
        >
          <h1>Cannot reach the 3PIN backend</h1>
          <p className={common.muted}>{config.error.message}</p>
          <button
            type="button"
            className={`${common.button} ${common.primary}`}
            onClick={() => {
              void queryClient.invalidateQueries({
                queryKey: queryKeys.config,
              });
            }}
          >
            Retry
          </button>
        </section>
      </main>
    );
  }
  return <RouterProvider router={router} />;
}

export function App({
  router,
  bootstrapError = null,
}: {
  router: AppRouter;
  bootstrapError?: string | null;
}) {
  const [queryClient] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: {
            retry: false,
            refetchOnWindowFocus: false,
          },
        },
      }),
  );
  return (
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
        <ConfigGate router={router} bootstrapError={bootstrapError} />
      </ToastProvider>
    </QueryClientProvider>
  );
}
