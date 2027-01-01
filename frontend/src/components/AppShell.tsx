import { Outlet } from "react-router-dom";

import styles from "./AppShell.module.css";
import { HealthIndicator } from "./HealthIndicator";
import { Sidebar } from "./Sidebar";
import { ThemeToggle } from "./ThemeToggle";

export function AppShell() {
  return (
    <div className={styles.appShell}>
      <Sidebar />
      <div className={styles.workspace}>
        <header className={styles.topbar}>
          <HealthIndicator />
          <ThemeToggle />
        </header>
        <main className={styles.content}>
          <Outlet />
        </main>
      </div>
    </div>
  );
}
