import { useEffect, useState } from "react";
import { useAuth } from "@/auth/AuthContext";
import { listPatients, switchPatient } from "@/api/endpoints";
import { apiErrorMessage } from "@/api/client";
import type { PatientOption } from "@/api/endpoints";
import styles from "./Sidebar.module.css";

export function Sidebar() {
  const { label, patientId, role, login, logout } = useAuth();
  const isAdmin = role === "admin";

  const [patients, setPatients] = useState<PatientOption[]>([]);
  const [error, setError] = useState<string | null>(null);

  // Only an admin may list patients; a patient session would get a 403
  useEffect(() => {
    if (!isAdmin) return;
    let cancelled = false;
    listPatients()
      .then((data) => { if (!cancelled) setPatients(data); })
      .catch((err) => { if (!cancelled) setError(apiErrorMessage(err)); });
    return () => { cancelled = true; };
  }, [isAdmin]);

  // The new session replaces this one; AppPage is keyed by patient ID, so the chat and records reset
  const handleSwitch = async (id: string) => {
    setError(null);
    try {
      login(await switchPatient(id));
    } catch (err) {
      setError(apiErrorMessage(err));
    }
  };

  return (
    <aside className={styles.sidebar}>
      <div className={styles.userInfo}>
        <p className={styles.label}>
          Signed in as <strong>{label}</strong>
          {isAdmin && <span className={styles.adminBadge}>admin</span>}
        </p>
        <p className={styles.patientId}>Patient ID: {patientId}</p>
        {isAdmin && (
          <div className={styles.switcher}>
            <label htmlFor="switch-patient" className="label">Patient</label>
            <select
              id="switch-patient"
              className="input"
              value={patientId ?? ""}
              onChange={(e) => handleSwitch(e.target.value)}
              disabled={patients.length === 0}
            >
              {patients.length === 0 && <option value={patientId ?? ""}>{label}</option>}
              {patients.map((p) => (
                <option key={p.patient_id} value={p.patient_id}>{p.label}</option>
              ))}
            </select>
            {error && <p role="alert" className={styles.error}>{error}</p>}
          </div>
        )}
      </div>
      <button className={styles.logoutButton} onClick={() => logout()}>
        Log out
      </button>
    </aside>
  );
}
