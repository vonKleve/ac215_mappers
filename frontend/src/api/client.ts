import axios, { AxiosError } from "axios";
import { API_BASE_URL } from "@/env";
import type { ApiError } from "./types";

/**
 * Axios instance pre-configured for MAP backend:
 * - Base URL from env.ts (relative /api/v1 by default)
 * - X-MAP-Session header injected from AuthContext (set externally)
 * - 401 responses trigger a global logout event
 */

export const apiClient = axios.create({
  baseURL: API_BASE_URL,
  // Longer than the backend's own HAPI timeout (15 s), so the user sees the backend's error and
  // its trace ID, not our timeout. /me/ask sets its own, longer timeout.
  timeout: 30_000,
  headers: { "Content-Type": "application/json" },
});

// Store a reference to the logout function so the interceptor
// doesn't create a circular import with AuthContext.
let onSessionExpired: (() => void) | null = null;

export function registerSessionExpiryHandler(handler: () => void): void {
  onSessionExpired = handler;
}

// Request interceptor: attach session token
apiClient.interceptors.request.use((config) => {
  const token = getSessionToken();
  if (token) {
    config.headers["X-MAP-Session"] = token;
  }
  return config;
});

// Response interceptor: 401 → logout
apiClient.interceptors.response.use(
  (response) => response,
  (error: AxiosError<ApiError>) => {
    if (error.response?.status === 401 && onSessionExpired) {
      onSessionExpired();
    }
    return Promise.reject(error);
  }
);

/**
 * The session token is held in an AuthContext module-level variable.
 * This avoids a circular dependency while keeping the interceptor simple.
 */
let _getToken: (() => string | null) = () => null;

export function setTokenAccessor(fn: () => string | null): void {
  _getToken = fn;
}

function getSessionToken(): string | null {
  return _getToken();
}

/**
 * Extract a human-readable error message from a failed API call.
 */
export function apiErrorMessage(error: unknown): string {
  if (error instanceof AxiosError) {
    const detail = (error.response?.data as ApiError | undefined)?.detail;
    const traceId =
      (error.response?.data as ApiError | undefined)?.trace_id ||
      error.response?.headers?.["x-trace-id"];
    let msg = detail || `HTTP ${error.response?.status}: request failed`;
    if (traceId) {
      msg += ` (trace ID ${traceId})`;
    }
    return msg;
  }
  if (error instanceof Error) {
    return error.message;
  }
  return "An unknown error occurred.";
}

/**
 * Field-level messages from a FastAPI 422 body, keyed by field name
 * (e.g. { given: "String should have at least 1 character" }).
 * Returns null when the error is not a 422 validation error.
 */
export function validationErrors(error: unknown): Record<string, string> | null {
  if (!(error instanceof AxiosError) || error.response?.status !== 422) return null;
  const detail = (error.response.data as { detail?: unknown } | undefined)?.detail;
  if (!Array.isArray(detail)) return null;
  const fields: Record<string, string> = {};
  for (const item of detail as { loc?: unknown[]; msg?: string }[]) {
    const field = String(item.loc?.[item.loc.length - 1] ?? "");
    fields[field] = item.msg ?? "Invalid value";
  }
  return fields;
}
