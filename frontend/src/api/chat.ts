import { apiClient } from "./client";
import type { AskRequest, AskResponse } from "./types";

/** Timeout for /me/ask: 120 seconds, because an answer can take several model calls. */
export async function ask(
  request: AskRequest,
  signal?: AbortSignal
): Promise<AskResponse> {
  const { data } = await apiClient.post<AskResponse>("/me/ask", request, {
    timeout: 120_000,
    signal,
  });
  return data;
}
