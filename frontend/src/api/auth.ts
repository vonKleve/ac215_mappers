import { apiClient } from "./client";
import type {
  CreatePatientRequest,
  CreatePatientResponse,
  LoginRequest,
  LoginResponse,
  PatientOption,
} from "./types";

export async function login(request: LoginRequest): Promise<LoginResponse> {
  const { data } = await apiClient.post<LoginResponse>("/auth/login", request);
  return data;
}

export async function listPatients(): Promise<PatientOption[]> {
  const { data } = await apiClient.get<PatientOption[]>("/auth/patients");
  return data;
}

/** Sign-up: creates a patient with an empty record. No session needed. */
export async function createPatient(
  request: CreatePatientRequest
): Promise<CreatePatientResponse> {
  const { data } = await apiClient.post<CreatePatientResponse>("/patients", request, {
    timeout: 20_000,
  });
  return data;
}
