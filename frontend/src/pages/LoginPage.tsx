import { useState, useEffect } from "react";
import { Link, useNavigate, useSearchParams } from "react-router";
import { useAuth } from "@/auth/AuthContext";
import { login } from "@/api/endpoints";
import { apiErrorMessage } from "@/api/client";
import type { Role } from "@/api/endpoints";
import { Banner } from "@/components/Banner";
import styles from "./LoginPage.module.css";

export function LoginPage() {
  const { isAuthenticated, login: saveSession } = useAuth();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();

  const [role, setRole] = useState<Role>("patient");
  const [patientId, setPatientId] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const notice = searchParams.get("notice");

  // Redirect if already signed in
  useEffect(() => {
    if (isAuthenticated) {
      navigate("/app/chat", { replace: true });
    }
  }, [isAuthenticated, navigate]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);

    // An admin needs no ID: the server starts them on the first patient, and the sidebar switches
    const id = role === "admin" ? null : patientId.trim();

    if (id === "") {
      setError("Enter your patient ID.");
      return;
    }
    if (!password) {
      setError("Enter your password.");
      return;
    }

    setLoading(true);
    try {
      const session = await login(role, id, password);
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
            <legend className="label">Log in as</legend>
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

          {role === "patient" && (
            <div className={styles.field}>
              <label htmlFor="patient-id" className="label">Patient ID</label>
              <input
                id="patient-id"
                type="text"
                className="input"
                value={patientId}
                onChange={(e) => setPatientId(e.target.value)}
                placeholder="Enter your patient ID"
                autoComplete="username"
                autoFocus
              />
            </div>
          )}

          <div className={styles.field}>
            <label htmlFor="password" className="label">Password</label>
            <input
              id="password"
              type="password"
              className="input"
              value={password}
              maxLength={128}
              autoComplete="current-password"
              onChange={(e) => setPassword(e.target.value)}
            />
          </div>

          <button
            type="submit"
            className="button"
            disabled={loading}
          >
            {loading ? "Signing in…" : "Log in"}
          </button>
        </form>

        <p className="caption">
          No patient yet? <Link to="/signup">Create a patient</Link>
        </p>
      </div>
    </div>
  );
}
