/**
 * Calls to MAP's backend. The browser only ever calls its own origin: nginx (and Vite in dev)
 * forwards /api/ to the backend, so there is no base URL to configure and no CORS.
 */

const BASE = "/api/v1";
// Longer than the backend's own HAPI timeout (15 s), so the user sees the backend's error and its
// trace ID, not ours. /me/ask passes its own, longer timeout.
const DEFAULT_TIMEOUT_MS = 30_000;

// The session, set by AuthContext at login and logout
let sessionToken: string | null = null;
let onSessionExpired: () => void = () => {};

export function setSessionToken(token: string | null): void {
  sessionToken = token;
}

export function setSessionExpiredHandler(handler: () => void): void {
  onSessionExpired = handler;
}

/** A non-2xx answer: its status, its JSON body if any, and the trace ID that finds it in the logs. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly body: { detail?: unknown } | null,
    readonly traceId: string | null,
  ) {
    super(`HTTP ${status}`);
  }
}

interface Options {
  method?: "GET" | "POST";
  body?: unknown;
  params?: Record<string, string | number>;
  timeoutMs?: number;
}

export async function api<T>(path: string, options: Options = {}): Promise<T> {
  const { method = "GET", body, params, timeoutMs = DEFAULT_TIMEOUT_MS } = options;
  const query = params
    ? "?" + new URLSearchParams(Object.entries(params).map(([k, v]) => [k, String(v)]))
    : "";
  const headers: Record<string, string> = {};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (sessionToken) headers["X-MAP-Session"] = sessionToken;

  let response: Response;
  try {
    response = await fetch(BASE + path + query, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout(timeoutMs),
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "TimeoutError") {
      throw new Error(`The server did not answer within ${timeoutMs / 1000} s.`, { cause: error });
    }
    throw new Error("Could not reach the server.", { cause: error });
  }

  const isJson = response.headers.get("content-type")?.includes("application/json");
  const data = isJson ? await response.json() : null;
  if (!response.ok) {
    // 401: the session is missing or expired, so the user must log in again
    if (response.status === 401 && sessionToken) onSessionExpired();
    throw new ApiError(response.status, data, data?.trace_id ?? response.headers.get("X-Trace-ID"));
  }
  return data as T;
}

/** The message to show for a failed call: the backend's detail, with its trace ID. */
export function apiErrorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    const detail = error.body?.detail;
    const message = typeof detail === "string" ? detail : `Request failed (HTTP ${error.status}).`;
    return error.traceId ? `${message} (trace ID ${error.traceId})` : message;
  }
  return error instanceof Error ? error.message : "Something went wrong.";
}

/**
 * Field-level messages from a FastAPI 422 body, keyed by field name
 * (e.g. { given: "String should have at least 1 character" }); null for any other error.
 */
export function validationErrors(error: unknown): Record<string, string> | null {
  if (!(error instanceof ApiError) || error.status !== 422) return null;
  const detail = error.body?.detail;
  if (!Array.isArray(detail)) return null;
  const fields: Record<string, string> = {};
  for (const item of detail as { loc?: unknown[]; msg?: string }[]) {
    fields[String(item.loc?.at(-1) ?? "")] = item.msg ?? "Invalid value";
  }
  return fields;
}
