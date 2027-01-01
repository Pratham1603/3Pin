import { useHealthQuery } from "../api/queries";
import styles from "./HealthIndicator.module.css";

export function HealthIndicator() {
  const health = useHealthQuery();
  let label = "Checking API…";
  let state = "pending";

  if (health.isError) {
    label = "API unavailable";
    state = "down";
  } else if (health.data) {
    if (health.data.status === "ok" && health.data.storage === "ok") {
      label = "API ok · storage ok";
      state = "ok";
    } else {
      label = "API degraded";
      state = "degraded";
    }
  }

  return (
    <div
      className={styles.health}
      data-state={state}
      data-testid="health-indicator"
      role="status"
      aria-live="polite"
    >
      <span className={styles.dot} aria-hidden="true" />
      <span>{label}</span>
    </div>
  );
}
