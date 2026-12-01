import { useEffect, useState } from "react";
import { Outlet, NavLink, useLocation, useNavigate } from "react-router";
import { Banner } from "@/components/Banner";
import { Sidebar } from "@/features/sidebar/Sidebar";
import type { ChatMessage } from "@/api/endpoints";
import type { LoadedRecords, SessionData } from "@/session/SessionData";
import styles from "./AppPage.module.css";

export function AppPage() {
  const navigate = useNavigate();
  const location = useLocation();

  // Kept here, not in the panels, so switching tabs keeps the chat and the loaded records
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [recordTypes, setRecordTypes] = useState<string[] | null>(null);
  const [loadedRecords, setLoadedRecords] = useState<Record<string, LoadedRecords>>({});
  const [lastRecordType, setLastRecordType] = useState("");
  const sessionData: SessionData = {
    messages, setMessages, recordTypes, setRecordTypes, loadedRecords, setLoadedRecords,
    lastRecordType, setLastRecordType,
  };

  // Right after sign-up: the new ID, once. The patient needs it to log in again.
  const [newPatientId, setNewPatientId] = useState<string | null>(
    (location.state as { newPatientId?: string } | null)?.newPatientId ?? null
  );
  useEffect(() => {
    // Clear the history entry's state so a reload does not show the ID again
    if (location.state) navigate(location.pathname, { replace: true, state: null });
  }, [location.state, location.pathname, navigate]);

  return (
    <div className={styles.layout}>
      <Sidebar />
      <main className={styles.main}>
        <nav className={styles.tabs}>
          <NavLink
            to="/app/chat"
            className={({ isActive }) =>
              `${styles.tab} ${isActive ? styles.tabActive : ""}`
            }
          >
            Chat
          </NavLink>
          <NavLink
            to="/app/records"
            className={({ isActive }) =>
              `${styles.tab} ${isActive ? styles.tabActive : ""}`
            }
          >
            Records
          </NavLink>
        </nav>
        {newPatientId && (
          <Banner
            variant="success"
            message={`Your patient was created. Save this ID: you need it and your password to log in again. ${newPatientId}`}
            onDismiss={() => setNewPatientId(null)}
          />
        )}
        <div className={styles.content}>
          <Outlet context={sessionData} />
        </div>
      </main>
    </div>
  );
}
