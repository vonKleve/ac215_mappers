import { afterEach, describe, expect, it, vi } from "vitest";
import { api, ApiError, apiErrorMessage, setSessionExpiredHandler, setSessionToken, validationErrors } from "./client";

function jsonResponse(status: number, body: unknown, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

afterEach(() => {
  vi.unstubAllGlobals();
  setSessionToken(null);
  setSessionExpiredHandler(() => {});
});

describe("apiErrorMessage", () => {
  it("shows the backend's detail with the trace ID", () => {
    const error = new ApiError(400, { detail: "Bad patient" }, "abc123");
    expect(apiErrorMessage(error)).toBe("Bad patient (trace ID abc123)");
  });

  it("omits the trace ID when there is none", () => {
    expect(apiErrorMessage(new ApiError(404, { detail: "Not found" }, null))).toBe("Not found");
  });

  it("falls back to the status when the detail is not a string", () => {
    expect(apiErrorMessage(new ApiError(500, null, null))).toBe("Request failed (HTTP 500).");
  });

  it("uses the message of a plain error and a generic text for anything else", () => {
    expect(apiErrorMessage(new Error("Could not reach the server."))).toBe("Could not reach the server.");
    expect(apiErrorMessage("boom")).toBe("Something went wrong.");
  });
});

describe("validationErrors", () => {
  it("maps a 422 body to messages by field name", () => {
    const error = new ApiError(
      422,
      { detail: [{ loc: ["body", "given"], msg: "String should have at least 1 character" }, { loc: ["body", "gender"] }] },
      null,
    );
    expect(validationErrors(error)).toEqual({
      given: "String should have at least 1 character",
      gender: "Invalid value",
    });
  });

  it("returns null for other statuses, other shapes and other errors", () => {
    expect(validationErrors(new ApiError(400, { detail: [] }, null))).toBeNull();
    expect(validationErrors(new ApiError(422, { detail: "nope" }, null))).toBeNull();
    expect(validationErrors(new Error("x"))).toBeNull();
  });
});

describe("api", () => {
  it("sends the session token and the JSON body", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(200, { ok: true }));
    vi.stubGlobal("fetch", fetchMock);
    setSessionToken("tok");

    await expect(api("/x", { method: "POST", body: { a: 1 }, params: { offset: 5 } })).resolves.toEqual({ ok: true });

    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe("/api/v1/x?offset=5");
    expect(init.headers).toEqual({ "Content-Type": "application/json", "X-MAP-Session": "tok" });
    expect(init.body).toBe('{"a":1}');
  });

  it("throws an ApiError carrying the trace ID from the body, else from the header", async () => {
    vi.stubGlobal("fetch", vi.fn()
      .mockResolvedValueOnce(jsonResponse(500, { detail: "x", trace_id: "from-body" }))
      .mockResolvedValueOnce(jsonResponse(500, { detail: "x" }, { "X-Trace-ID": "from-header" })));

    await expect(api("/x")).rejects.toMatchObject({ status: 500, traceId: "from-body" });
    await expect(api("/x")).rejects.toMatchObject({ status: 500, traceId: "from-header" });
  });

  it("reports a network failure as an unreachable server", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("fetch failed")));
    await expect(api("/x")).rejects.toThrow("Could not reach the server.");
  });

  it("reports a timeout with its length", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new DOMException("timed out", "TimeoutError")));
    await expect(api("/x", { timeoutMs: 5000 })).rejects.toThrow("The server did not answer within 5 s.");
  });

  describe("session-expired handler", () => {
    it("fires on a 401 when a token is set", async () => {
      const handler = vi.fn();
      setSessionExpiredHandler(handler);
      setSessionToken("tok");
      vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse(401, { detail: "Expired" })));

      await expect(api("/x")).rejects.toBeInstanceOf(ApiError);
      expect(handler).toHaveBeenCalledOnce();
    });

    it("does not fire on a 401 without a token (a failed login)", async () => {
      const handler = vi.fn();
      setSessionExpiredHandler(handler);
      vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse(401, { detail: "Wrong password" })));

      await expect(api("/x")).rejects.toBeInstanceOf(ApiError);
      expect(handler).not.toHaveBeenCalled();
    });

    it("does not fire on other errors", async () => {
      const handler = vi.fn();
      setSessionExpiredHandler(handler);
      setSessionToken("tok");
      vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse(403, { detail: "No" })));

      await expect(api("/x")).rejects.toBeInstanceOf(ApiError);
      expect(handler).not.toHaveBeenCalled();
    });
  });
});
