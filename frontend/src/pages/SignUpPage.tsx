import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useAuth } from "@/auth/AuthContext";
import { createPatient, login } from "@/api/auth";
import { apiErrorMessage, validationErrors } from "@/api/client";
import type { Gender } from "@/api/types";
import { Banner } from "@/components/Banner";
import styles from "./LoginPage.module.css";

const GENDERS: Gender[] = ["female", "male", "other", "unknown"]; // FHIR's values, which the backend accepts

const today = () => new Date().toISOString().slice(0, 10);

export function SignUpPage() {
  const { login: saveSession } = useAuth();
  const navigate = useNavigate();

  const [given, setGiven] = useState("");
  const [family, setFamily] = useState("");
  const [birthDate, setBirthDate] = useState("");
  const [gender, setGender] = useState<Gender>("female");
  const [error, setError] = useState<string | null>(null);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(false);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setFieldErrors({});

    if (!given.trim() || !family.trim() || !birthDate) {
      setError("Enter a given name, a family name and a birth date.");
      return;
    }

    setLoading(true);
    try {
      const created = await createPatient({
        given,
        family,
        birth_date: birthDate,
        gender,
      });
      // Log in as the new patient; the first screen shows the new ID once.
      const session = await login({ role: "patient", patient_id: created.patient_id });
      saveSession(session);
      navigate("/app/chat", {
        replace: true,
        state: { newPatientId: created.patient_id },
      });
    } catch (err) {
      const fields = validationErrors(err);
      if (fields) {
        setFieldErrors(fields);
        setError("Check the details below.");
      } else {
        setError(apiErrorMessage(err));
      }
    } finally {
      setLoading(false);
    }
  };

  const fieldError = (name: string) =>
    fieldErrors[name] ? <p role="alert" className={styles.fieldError}>{fieldErrors[name]}</p> : null;

  return (
    <div className={styles.page}>
      <div className={styles.card}>
        <h1 className={styles.title}>Create a patient</h1>
        <p className={styles.subtitle}>
          Creates a new patient with an empty record. Use made-up details only.
        </p>

        {error && <Banner variant="error" message={error} onDismiss={() => setError(null)} />}

        <form onSubmit={handleSubmit} className={styles.form}>
          <div className={styles.field}>
            <label htmlFor="given" className={styles.label}>Given name</label>
            <input
              id="given"
              type="text"
              className={styles.input}
              value={given}
              maxLength={100}
              onChange={(e) => setGiven(e.target.value)}
              autoFocus
            />
            {fieldError("given")}
          </div>

          <div className={styles.field}>
            <label htmlFor="family" className={styles.label}>Family name</label>
            <input
              id="family"
              type="text"
              className={styles.input}
              value={family}
              maxLength={100}
              onChange={(e) => setFamily(e.target.value)}
            />
            {fieldError("family")}
          </div>

          <div className={styles.field}>
            <label htmlFor="birth-date" className={styles.label}>Birth date</label>
            <input
              id="birth-date"
              type="date"
              className={styles.input}
              value={birthDate}
              min="1900-01-01"
              max={today()}
              onChange={(e) => setBirthDate(e.target.value)}
            />
            {fieldError("birth_date")}
          </div>

          <div className={styles.field}>
            <label htmlFor="gender" className={styles.label}>Gender</label>
            <select
              id="gender"
              className={styles.select}
              value={gender}
              onChange={(e) => setGender(e.target.value as Gender)}
            >
              {GENDERS.map((g) => (
                <option key={g} value={g}>{g}</option>
              ))}
            </select>
            {fieldError("gender")}
          </div>

          <button type="submit" className={styles.button} disabled={loading}>
            {loading ? "Creating…" : "Create patient"}
          </button>
        </form>

        <p className={styles.caption}>
          Already have a patient ID? <Link to="/login">Log in</Link>
        </p>
      </div>
    </div>
  );
}
