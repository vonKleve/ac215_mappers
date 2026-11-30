import { useAuth } from "@/auth/AuthContext";
import styles from "./Sidebar.module.css";

export function Sidebar() {
  const { label, patientId, role, logout } = useAuth();
  const isAdmin = role === "admin";

  return (
    <aside className={styles.sidebar}>
      <div className={styles.userInfo}>
        <p className={styles.label}>
          Signed in as <strong>{label}</strong>
          {isAdmin && <span className={styles.adminBadge}>admin</span>}
        </p>
        <p className={styles.patientId}>Patient ID: {patientId}</p>
      </div>
      <button className={styles.logoutButton} onClick={() => logout()}>
        Log out
      </button>
    </aside>
  );
}
