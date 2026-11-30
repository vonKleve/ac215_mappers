/** Every backend endpoint the frontend calls, with its request and response shapes. */
import { api } from "./client";

export type Role = "patient" | "admin";
export type Gender = "female" | "male" | "other" | "unknown";

export interface PatientOption {
  patient_id: string;
  label: string;
}

export interface Session {
  token: string;
  role: Role;
  patient_id: string;
  label: string;
}

export interface RecordItem {
  id: string; // e.g. "Observation/123", as the chat cites it
  date: string | null; // YYYY-MM-DD
  text: string;
}

export interface RecordPage {
  records: RecordItem[];
  next_offset: number | null; // null on the last page
}

export interface ChatMessage {
  role: "user" | "assistant";
  content: string;
}

export const listPatients = () => api<PatientOption[]>("/auth/patients");

export const login = (role: Role, patientId: string) =>
  api<Session>("/auth/login", { method: "POST", body: { role, patient_id: patientId } });

/** Sign-up: a new patient with an empty record. No session needed. */
export const createPatient = (patient: { given: string; family: string; birth_date: string; gender: Gender }) =>
  api<PatientOption>("/patients", { method: "POST", body: patient, timeoutMs: 20_000 });

export const getRecordTypes = async () => (await api<{ types: string[] }>("/me/records")).types;

export const getRecordPage = (resourceType: string, offset: number) =>
  api<RecordPage>(`/me/records/${encodeURIComponent(resourceType)}`, { params: { offset } });

/** The whole conversation goes each time; an answer can take several model calls, hence 120 s. */
export const ask = async (messages: ChatMessage[]) =>
  (await api<{ response: string }>("/me/ask", { method: "POST", body: { messages }, timeoutMs: 120_000 })).response;
