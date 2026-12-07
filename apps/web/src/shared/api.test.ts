import { describe, expect, it } from "vitest";
import { ApiError, mapHttpStatusToMessage } from "./api";

describe("API error mapping", () => {
  it("maps HTTP status codes to clear user-facing messages", () => {
    expect(mapHttpStatusToMessage(401)).toContain("Authentication");
    expect(mapHttpStatusToMessage(403)).toContain("permission");
    expect(mapHttpStatusToMessage(408)).toContain("timed out");
    expect(mapHttpStatusToMessage(413)).toContain("size limit");
    expect(mapHttpStatusToMessage(429, undefined, 12)).toContain("12s");
    expect(mapHttpStatusToMessage(503)).toContain("server encountered an error");
  });

  it("preserves code, status, and requestId on ApiError", () => {
    const err = new ApiError("Rate limited", {
      status: 429,
      code: "RATE_LIMITED",
      requestId: "req-xyz",
      retryAfterSeconds: 15,
    });
    expect(err.status).toBe(429);
    expect(err.code).toBe("RATE_LIMITED");
    expect(err.requestId).toBe("req-xyz");
    expect(err.retryAfterSeconds).toBe(15);
  });
});
