import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { App } from "./App";
import { consumeBootstrapFragment } from "./auth/bootstrap";
import { defaultRouter } from "./router";
import { loadTheme } from "./theme";
import "./styles/tokens.css";
import "./styles/global.css";

document.documentElement.dataset.theme = loadTheme();

async function start() {
  const bootstrap = await consumeBootstrapFragment();
  const root = document.getElementById("root");
  if (!root) {
    throw new Error("Root element #root was not found.");
  }
  createRoot(root).render(
    <StrictMode>
      <App router={defaultRouter} bootstrapError={bootstrap.error} />
    </StrictMode>,
  );
}

void start();
