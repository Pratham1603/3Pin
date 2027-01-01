import { useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { exchangeApiToken } from "../api/client";
import { queryKeys } from "../api/queries";
import common from "../styles/common.module.css";

interface ConnectScreenProps {
  bootstrapError: string | null;
}

export function ConnectScreen({ bootstrapError }: ConnectScreenProps) {
  const queryClient = useQueryClient();
  const [token, setToken] = useState("");
  const [error, setError] = useState<string | null>(
    bootstrapError ? `Bootstrap failed: ${bootstrapError}` : null,
  );
  const [submitting, setSubmitting] = useState(false);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!token.trim()) {
      setError("Enter the API token to connect.");
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      await exchangeApiToken(token.trim());
      setToken("");
      await queryClient.invalidateQueries({ queryKey: queryKeys.config });
    } catch (exc) {
      setError(
        exc instanceof Error
          ? `Authentication failed: ${exc.message}`
          : "Authentication failed.",
      );
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <main className={common.connectScreen}>
      <section
        className={`${common.card} ${common.connectCard}`}
        aria-labelledby="connect-title"
      >
        <div className={common.connectBrand}>3PIN</div>
        <h1 id="connect-title">Connect to 3PIN</h1>
        <p className={common.muted}>
          Enter the per-launch API token printed in your terminal or stored in
          your environment. It is exchanged for an HttpOnly session cookie and
          never saved in browser storage.
        </p>
        <form className={common.connectForm} onSubmit={handleSubmit}>
          <label htmlFor="api-token">API token</label>
          <input
            id="api-token"
            name="api-token"
            type="password"
            autoComplete="off"
            value={token}
            onChange={(event) => setToken(event.target.value)}
            disabled={submitting}
          />
          {error ? (
            <p className={common.formError} role="alert">
              {error}
            </p>
          ) : null}
          <button
            type="submit"
            className={`${common.button} ${common.primary}`}
            disabled={submitting}
          >
            {submitting ? "Connecting…" : "Connect"}
          </button>
        </form>
      </section>
    </main>
  );
}
