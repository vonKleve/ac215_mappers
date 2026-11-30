/** Shared API types — request/response shapes for all endpoints. */

export interface PatientOption {
  patient_id: string;
  label: string;
}

export interface LoginRequest {
  role: "patient" | "admin";
  patient_id: string;
}

export interface LoginResponse {
  token: string;
  expires_at: string; // ISO 8601
  role: "patient" | "admin";
  patient_id: string;
  label: string;
}

export type Gender = "female" | "male" | "other" | "unknown";

export interface CreatePatientRequest {
  given: string;
  family: string;
  birth_date: string; // YYYY-MM-DD
  gender: Gender;
}

export interface CreatePatientResponse {
  patient_id: string;
  label: string;
}

export interface RecordTypesResponse {
  types: string[];
}

export interface RecordItem {
  id: string; // e.g. "Observation/123"
  date: string | null; // YYYY-MM-DD
  text: string;
}

export interface RecordPage {
  resource_type: string;
  offset: number;
  records: RecordItem[];
  next_offset: number | null;
}

export interface ChatMessage {
  role: "user" | "assistant";
  content: string;
}

export interface AskRequest {
  messages: ChatMessage[];
}

export interface AskResponse {
  response: string;
}

export interface ApiError {
  detail: string;
  error_class?: string;
  trace_id?: string;
}
