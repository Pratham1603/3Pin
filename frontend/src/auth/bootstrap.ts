import { exchangeBootstrapCode } from "../api/client";

export interface BootstrapResult {
  codeFound: boolean;
  error: string | null;
}

export async function consumeBootstrapFragment(): Promise<BootstrapResult> {
  if (typeof window === "undefined") {
    return { codeFound: false, error: null };
  }
  const rawHash = window.location.hash.startsWith("#")
    ? window.location.hash.slice(1)
    : "";
  if (!rawHash) {
    return { codeFound: false, error: null };
  }
  const params = new URLSearchParams(rawHash);
  const code = params.get("bootstrap");
  if (!code) {
    return { codeFound: false, error: null };
  }

  // Strip the fragment before the exchange so it leaves browser history/UI.
  const cleaned = `${window.location.pathname}${window.location.search}`;
  window.history.replaceState(null, "", cleaned);

  try {
    await exchangeBootstrapCode(code);
    return { codeFound: true, error: null };
  } catch (error) {
    return {
      codeFound: true,
      error:
        error instanceof Error
          ? error.message
          : "Session bootstrap failed.",
    };
  }
}
