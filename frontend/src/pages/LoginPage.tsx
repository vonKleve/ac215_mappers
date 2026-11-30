import { useState, useEffect } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { useAuth } from "@/auth/AuthContext";
import { login, listPatients } from "@/api/auth";
import { apiErrorMessage } from "@/api/client";
import type { PatientOption } from "@/api/types";
import { Banner } from "@/components/Banner";
import styles from "./LoginPage.module.css";

export function LoginPage() {
  const { isAuthenticated, login: saveSession } = useAuth();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();

  const [role, setRole] = useState<"patient" | "admin">("patient");
  const [patientId, setPatientId] = useState("");
  const [patients, setPatients] = useState<PatientOption[]>([]);
  const [selectedPatient, setSelectedPatient] = useState<PatientOption | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const notice = searchParams.get("notice");

  // Redirect if already signed in
  useEffect(() => {
    if (isAuthenticated) {
      navigate("/app/chat", { replace: true });
    }
  }, [isAuthenticated, navigate]);

  // Load patient list for admin
  useEffect(() => {
    if (role !== "admin") return;
    let cancelled = false;
    listPatients()
      .then((data) => {
        if (cancelled) return;
        setPatients(data);
        // Pick the first patient, as the Streamlit dropdown did, so Log in works right away
        setSelectedPatient((current) => current ?? data[0] ?? null);
      })
      .catch((err) => {
        if (!cancelled) setError(apiErrorMessage(err));
      });
    return () => { cancelled = true; };
  }, [role]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);

    // An admin logs in as the patient picked in the list, never as the typed ID
    const id = role === "admin" ? selectedPatient?.patient_id ?? "" : patientId.trim();

    if (!id) {
      setError(role === "admin" ? "Pick a patient." : "Enter your patient ID.");
      return;
    }

    setLoading(true);
    try {
      const session = await login({ role, patient_id: id });
      saveSession(session);
      navigate("/app/chat", { replace: true });
    } catch (err) {
      setError(apiErrorMessage(err));
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className={styles.page}>
      <div className={styles.card}>
        <h1 className={styles.title}>Medical Assistant Project (MAP)</h1>
        <p className={styles.subtitle}>
          Chat about a synthetic patient's medical record and browse the records.
          Answers cite the records they use.
        </p>

        {notice && <Banner variant="warning" message={notice} onDismiss={() => setSearchParams({}, { replace: true })} />}
        {error && <Banner variant="error" message={error} onDismiss={() => setError(null)} />}

        <form onSubmit={handleSubmit} className={styles.form}>
          <fieldset className={styles.roleGroup}>
            <legend className={styles.legend}>Log in as</legend>
            <label className={styles.radioLabel}>
              <input
                type="radio"
                name="role"
                value="patient"
                checked={role === "patient"}
                onChange={() => setRole("patient")}
              />
              Patient
            </label>
            <label className={styles.radioLabel}>
              <input
                type="radio"
                name="role"
                value="admin"
                checked={role === "admin"}
                onChange={() => setRole("admin")}
              />
              Admin
            </label>
          </fieldset>

          {role === "patient" ? (
            <div className={styles.field}>
              <label htmlFor="patient-id" className={styles.label}>Patient ID</label>
              <input
                id="patient-id"
                type="text"
                className={styles.input}
                value={patientId}
                onChange={(e) => setPatientId(e.target.value)}
                placeholder="Enter your patient ID"
                autoFocus
              />
            </div>
          ) : (
            <div className={styles.field}>
              <label htmlFor="patient-select" className={styles.label}>Patient</label>
              <select
                id="patient-select"
                className={styles.select}
                value={selectedPatient?.patient_id ?? ""}
                onChange={(e) => {
                  const found = patients.find((p) => p.patient_id === e.target.value);
                  setSelectedPatient(found ?? null);
                }}
              >
                <option value="" disabled>
                  {patients.length === 0 ? "Loading patients…" : "Select a patient"}
                </option>
                {patients.map((p) => (
                  <option key={p.patient_id} value={p.patient_id}>
                    {p.label}
                  </option>
                ))}
              </select>
              {selectedPatient && (
                <p className={styles.caption}>Patient ID: {selectedPatient.patient_id}</p>
              )}
            </div>
          )}

          <button
            type="submit"
            className={styles.button}
            disabled={loading}
          >
            {loading ? "Signing in…" : "Log in"}
          </button>
        </form>

        <p className={styles.caption}>
          No patient yet? <Link to="/signup">Create a patient</Link>
        </p>
      </div>
    </div>
  );
}
