/**
 * The delivery data layer: transport, headers, shape guards, error
 * classification and the idempotency-key rules.
 *
 * Everything here is asserted against the backend's own contract — which writes
 * carry which header, which statuses act off the status line, which refusals
 * leave the outcome unknown — not against this module's convenience.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError, parseETagVersion } from "../lib/api";
import {
  DELIVERY_CODE_TABLE,
  DELIVERY_TIMEOUT_MS,
  currentVersionOf,
  deliveryApi,
  deliveryErrorCode,
  fieldErrors,
  isBusinessConflict,
  isIfMatchRequired,
  isVersionConflict,
  newIdempotencyKey,
  outcomeUnknown,
  parseRecordId,
} from "../lib/deliveryApi";
import {
  activityList,
  deliveryError,
  envelope,
  memberList,
  milestoneList,
  progressOut,
  projectDetail,
  projectList,
  reviewList,
  taskDetail,
  taskList,
} from "./deliveryFixtures";

type Handler = (url: string, init: RequestInit) => Response | Promise<Response>;

let handler: Handler;
const fetchMock = vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) =>
  handler(String(input), init),
);

function json(status: number, body: unknown, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

function lastCall() {
  const call = fetchMock.mock.calls[fetchMock.mock.calls.length - 1];
  const init = (call?.[1] ?? {}) as RequestInit;
  const raw = (init.headers ?? {}) as Record<string, string>;
  // `apiFetch` normalises header names through `new Headers`, so they arrive
  // lower-cased; read them case-insensitively rather than pinning the casing.
  const header = (name: string) =>
    Object.entries(raw).find(([key]) => key.toLowerCase() === name.toLowerCase())?.[1];
  return { url: String(call?.[0]), init, header };
}

beforeEach(() => {
  fetchMock.mockClear();
  handler = () => json(200, envelope({ items: [], total: 0 }));
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("delivery reads", () => {
  const reads: Array<[string, () => Promise<unknown>, unknown]> = [
    ["/api/v1/platform/projects", () => deliveryApi.projects(), projectList()],
    ["/api/v1/platform/projects/12", () => deliveryApi.project(12), projectDetail()],
    ["/api/v1/platform/projects/12/progress", () => deliveryApi.progress(12), progressOut()],
    ["/api/v1/platform/projects/12/milestones", () => deliveryApi.milestones(12), milestoneList()],
    ["/api/v1/platform/projects/12/members", () => deliveryApi.members(12), memberList()],
    ["/api/v1/platform/projects/12/activity", () => deliveryApi.activity(12), activityList()],
    ["/api/v1/platform/projects/12/tasks", () => deliveryApi.tasks(12), taskList()],
    ["/api/v1/platform/projects/12/tasks/301", () => deliveryApi.task(12, 301), taskDetail()],
    ["/api/v1/platform/reviews", () => deliveryApi.reviews(), reviewList()],
  ];

  it.each(reads)("%s is a credentialed GET", async (path, read, data) => {
    handler = () => json(200, envelope(data));
    await read();
    const { url, init } = lastCall();
    expect(url).toBe(path);
    expect(init.method).toBe("GET");
    expect(init.credentials).toBe("include");
  });

  it("sends the task list filters and the board order", async () => {
    handler = () => json(200, envelope(taskList()));
    await deliveryApi.tasks(12, { order: "board", status: "in_review", committed: true, milestone_id: 51, limit: 100, offset: 50 });
    const [path, search] = lastCall().url.split("?");
    expect(path).toBe("/api/v1/platform/projects/12/tasks");
    // Asserted as parameters, not as one ordered string: the order of a query
    // string is not part of the contract, the names and values are.
    expect(Object.fromEntries(new URLSearchParams(search))).toEqual({
      milestone_id: "51", status: "in_review", committed: "true", order: "board", limit: "100", offset: "50",
    });
  });

  it("omits a null filter rather than sending the word null", async () => {
    handler = () => json(200, envelope(reviewList()));
    await deliveryApi.reviews({ project_id: null, submitted_by_user_id: 7, limit: 50, offset: 0 });
    const search = new URLSearchParams(lastCall().url.split("?")[1]);
    expect(search.has("project_id")).toBe(false);
    expect(Object.fromEntries(search)).toEqual({ submitted_by_user_id: "7", limit: "50", offset: "0" });
  });

  it("reads the object version off a quoted ETag", async () => {
    handler = () => json(200, envelope(projectDetail()), { ETag: '"9"' });
    await expect(deliveryApi.project(12)).resolves.toMatchObject({ version: 9 });
  });

  it.each([['W/"4"', 4], ['"0"', 0], ["9", null], ['"abc"', null], ["", null]])(
    "ETag %s reads as version %s",
    (raw, expected) => {
      expect(parseETagVersion({ get: () => (raw === "" ? null : (raw as string)) })).toBe(expected);
    },
  );

  it("refuses a 200 whose list payload is not a list", async () => {
    handler = () => json(200, envelope({ username: "synth_admin" }));
    await expect(deliveryApi.reviews()).rejects.toMatchObject({ code: "malformed_response" });
  });

  it("refuses a 200 whose total is not a count", async () => {
    handler = () => json(200, envelope({ items: [], total: "0" }));
    await expect(deliveryApi.projects()).rejects.toMatchObject({ code: "malformed_response" });
  });

  it("refuses a 200 whose record carries no id", async () => {
    handler = () => json(200, envelope({ name: "Academy Platform" }));
    await expect(deliveryApi.project(12)).rejects.toMatchObject({ code: "malformed_response" });
  });

  it("acts on a refusal from the status line, without waiting for the body", async () => {
    // A body that never arrives. Awaiting it would leave the refused record on
    // screen for as long as it took to never come; the status is the answer.
    handler = () =>
      new Response(new ReadableStream({ start() { /* never enqueues, never closes */ } }), {
        status: 404,
        headers: { "Content-Type": "application/json" },
      });
    await expect(deliveryApi.project(12)).rejects.toMatchObject({ status: 404 });
  });

  it("does wait for a write's body, because its code is the answer", async () => {
    // The mirror of the test above: a write reads `error.code` out of the body,
    // so it may not act off the status line.
    handler = () => json(409, deliveryError("LAST_MANAGER", "A project keeps a manager."));
    await expect(
      deliveryApi.deleteMember(12, 31, { ifMatch: 2, idempotencyKey: "k" }),
    ).rejects.toMatchObject({ code: "LAST_MANAGER" });
  });

  it("raises its own deadline as a neutral 408, never as a refusal", async () => {
    vi.useFakeTimers();
    handler = () => new Promise<Response>(() => {});
    const pending = deliveryApi.projects();
    const assertion = expect(pending).rejects.toMatchObject({ status: 408, code: "delivery_timeout" });
    await vi.advanceTimersByTimeAsync(DELIVERY_TIMEOUT_MS + 1);
    await assertion;
  });

  it("asks nothing for a path id this app cannot use", () => {
    expect(parseRecordId("12")).toBe(12);
    expect(parseRecordId("demo")).toBeNull();
    expect(parseRecordId("0")).toBeNull();
    expect(parseRecordId("-3")).toBeNull();
    expect(parseRecordId("1.5")).toBeNull();
    expect(parseRecordId(undefined)).toBeNull();
  });
});

describe("delivery writes", () => {
  beforeEach(() => {
    handler = () => json(200, envelope(taskDetail()), { ETag: '"7"' });
  });

  it("sends If-Match quoted and Idempotency-Key as given", async () => {
    await deliveryApi.acceptTask(12, 301, { note: "" }, { ifMatch: 6, idempotencyKey: "key-1" });
    const { url, init, header } = lastCall();
    expect(url).toBe("/api/v1/platform/projects/12/tasks/301/accept");
    expect(init.method).toBe("POST");
    expect(header("If-Match")).toBe('"6"');
    expect(header("Idempotency-Key")).toBe("key-1");
    expect(header("Content-Type")).toBe("application/json");
    expect(init.body).toBe(JSON.stringify({ note: "" }));
  });

  it("sends no If-Match when the caller has no version to name", async () => {
    // Creates carry `Idempotency-Key` only: the backend's `create_task` has no
    // `parse_if_match`, and inventing a version here would be a guess.
    await deliveryApi.createTask(12, { title: "T", description: "", weight: 3 }, { idempotencyKey: "key-2" });
    expect(lastCall().header("If-Match")).toBeUndefined();
    expect(lastCall().header("Idempotency-Key")).toBe("key-2");
  });

  it("reports a replayed idempotent write", async () => {
    handler = () => json(200, envelope(taskDetail()), { "Idempotency-Replayed": "true", ETag: '"7"' });
    await expect(
      deliveryApi.acceptTask(12, 301, { note: "" }, { ifMatch: 6, idempotencyKey: "key-1" }),
    ).resolves.toMatchObject({ replayed: true, version: 7 });
  });

  it("sends the project icon as raw bytes with its own media type", async () => {
    handler = () => json(200, envelope({ icon: {}, project: {} }));
    const bytes = new Uint8Array([137, 80, 78, 71]);
    await deliveryApi.putIcon(12, bytes, "image/png", { ifMatch: 9, idempotencyKey: "key-3" });
    const { url, init, header } = lastCall();
    expect(url).toBe("/api/v1/platform/projects/12/icon");
    expect(init.method).toBe("PUT");
    expect(header("Content-Type")).toBe("image/png");
    expect(init.body).toBe(bytes);
  });

  it("reads a write's error body, unlike a read", async () => {
    handler = () => json(409, deliveryError("SELF_ACCEPTANCE_FORBIDDEN", "Acceptance is never self."));
    await expect(
      deliveryApi.acceptTask(12, 301, { note: "" }, { ifMatch: 6, idempotencyKey: "k" }),
    ).rejects.toMatchObject({ status: 409, code: "SELF_ACCEPTANCE_FORBIDDEN" });
  });

  it("mints a different key every time it is asked for one", () => {
    const keys = new Set(Array.from({ length: 20 }, () => newIdempotencyKey()));
    expect(keys.size).toBe(20);
  });

  /**
   * The 422 a form actually receives, end to end: the exact envelope
   * `backend/app/main.py`'s `RequestValidationError` handler answers —
   * `error.code = "VALIDATION_ERROR"` and `error.details.errors`, each row
   * trimmed by `safe_validation_errors` to `{type, loc, msg}`.
   *
   * This goes through the transport rather than a hand-built `ApiError`
   * because that is where the shape is decided: `parseError` keeps
   * `error.details` whole, so `fieldErrors` has to read the key the API sends.
   * It read `details.detail` instead, so every field message the backend sent
   * was dropped and a form showed a bare "could not be saved" with nothing
   * marked.
   */
  it("keys a 422's field messages off the envelope the API answers", async () => {
    handler = () =>
      json(422, {
        data: null,
        meta: {},
        error: {
          code: "VALIDATION_ERROR",
          message: "Request validation failed",
          details: {
            errors: [
              { type: "string_too_short", loc: ["body", "name"], msg: "String should have at least 1 character" },
              { type: "missing", loc: ["body", "description"], msg: "Field required" },
            ],
          },
        },
      });

    const caught = await deliveryApi
      .patchProject(12, { name: "" }, { ifMatch: 9, idempotencyKey: "k" })
      .catch((error: unknown) => error);

    expect(caught).toBeInstanceOf(ApiError);
    expect((caught as ApiError).status).toBe(422);
    expect((caught as ApiError).code).toBe("VALIDATION_ERROR");
    expect(fieldErrors(caught)).toEqual({
      name: "String should have at least 1 character",
      description: "Field required",
    });
  });
});

describe("error classification", () => {
  const error = (status: number, code = "api_error", details?: Record<string, unknown>) =>
    new ApiError("m", { status, code, details });

  it("recognises the contract's own codes and nothing else", () => {
    expect(deliveryErrorCode(error(409, "LAST_MANAGER"))).toBe("LAST_MANAGER");
    expect(deliveryErrorCode(error(409, "NOT_A_CODE"))).toBeNull();
    expect(deliveryErrorCode(new Error("plain"))).toBeNull();
  });

  /**
   * The W6 half of the same union.
   *
   * This table was a hand-written `new Set<string>([…])` the compiler could not
   * check against `DeliveryErrorCode`, so commit `80aade6` widening the union
   * with the eighteen document codes left it eighteen codes behind in silence —
   * `deliveryErrorCode()` answered `null` for every one of them, which in
   * `deliveryMessage` is the difference between the shared sentence for a code
   * and the server's raw `message`. Nothing failed, because the documents tab
   * happens to resolve through its own `documentErrorCode`.
   */
  it("round-trips a W6 document code, not just the W5 ones", () => {
    expect(deliveryErrorCode(error(409, "DOCUMENT_ARCHIVED"))).toBe("DOCUMENT_ARCHIVED");
    expect(deliveryErrorCode(error(409, "DOCUMENT_REVISION_LIMIT_REACHED"))).toBe(
      "DOCUMENT_REVISION_LIMIT_REACHED",
    );
    expect(deliveryErrorCode(error(403, "APPROVAL_REQUIRES_HUMAN_SESSION"))).toBe(
      "APPROVAL_REQUIRES_HUMAN_SESSION",
    );
    expect(deliveryErrorCode(error(413, "REQUEST_TOO_LARGE"))).toBe("REQUEST_TOO_LARGE");
  });

  /**
   * Exhaustive by annotation, and the whole union by value.
   *
   * `DELIVERY_CODE_TABLE` is typed `Record<DeliveryErrorCode, true>`, so a code
   * the contract adds is a missing key (TS2741) and one it removes is an excess
   * property (TS2353) — the typecheck is the real guard. This walks the keys it
   * forces into existence and checks each one actually answers, which is the
   * part a type cannot say: the Set is built from this object, and a classifier
   * reading a *different* list would pass the typecheck and fail here.
   */
  it("answers for every member of the contract union", () => {
    const codes = Object.keys(DELIVERY_CODE_TABLE);
    expect(codes.length).toBeGreaterThan(50);
    for (const code of codes) {
      expect(deliveryErrorCode(error(409, code))).toBe(code);
    }
  });

  it("tells 412, 428 and 409 apart", () => {
    expect(isVersionConflict(error(412, "VERSION_CONFLICT"))).toBe(true);
    expect(isIfMatchRequired(error(428, "IF_MATCH_REQUIRED"))).toBe(true);
    expect(isBusinessConflict(error(409, "INVALID_TRANSITION"))).toBe(true);
    expect(isVersionConflict(error(409))).toBe(false);
  });

  it("reads the version a 412 published, and never invents one", () => {
    expect(currentVersionOf(error(412, "VERSION_CONFLICT", { current_version: 11 }))).toBe(11);
    expect(currentVersionOf(error(412, "VERSION_CONFLICT", { current_version: "11" }))).toBeNull();
    expect(currentVersionOf(error(412, "VERSION_CONFLICT"))).toBeNull();
  });

  it("reads 422 field errors from every shape the platform emits", () => {
    // What the API answers: `details.errors`, rows of {type, loc, msg}.
    expect(
      fieldErrors(
        error(422, "VALIDATION_ERROR", {
          errors: [
            { type: "missing", loc: ["body", "title"], msg: "Field required" },
            { type: "greater_than", loc: ["body", "weight"], msg: "Input should be greater than 0" },
          ],
        }),
      ),
    ).toEqual({ title: "Field required", weight: "Input should be greater than 0" });
    // A delivery refusal naming its own fields: a flat map.
    expect(fieldErrors(error(422, "unprocessable_entity", { weight: "must be positive" }))).toEqual({
      weight: "must be positive",
    });
    // FastAPI's raw array, as `api.ts` wraps a bare top-level `{detail: [...]}`.
    expect(
      fieldErrors(
        error(422, "unprocessable_entity", {
          detail: [{ loc: ["body", "title"], msg: "field required" }],
        }),
      ),
    ).toEqual({ title: "field required" });
    // Both keys present: `errors` is the one the envelope handler writes.
    expect(
      fieldErrors(
        error(422, "VALIDATION_ERROR", {
          errors: [{ loc: ["body", "title"], msg: "from errors" }],
          detail: [{ loc: ["body", "title"], msg: "from detail" }],
        }),
      ),
    ).toEqual({ title: "from errors" });
    // A row that names no field, or carries no message, marks nothing.
    expect(
      fieldErrors(
        error(422, "VALIDATION_ERROR", {
          errors: [{ loc: [], msg: "nowhere" }, { loc: ["body", "title"] }, "junk", null],
        }),
      ),
    ).toEqual({});
    expect(fieldErrors(error(409, "LAST_MANAGER"))).toEqual({});
  });

  it("calls an answered refusal certain and everything else unknown", () => {
    // The server answered: nothing was written, so a retry is a fresh intent.
    for (const status of [400, 403, 404, 409, 412, 413, 422, 428, 429]) {
      expect(outcomeUnknown(error(status))).toBe(false);
    }
    // Nobody answered, or the answer was our own deadline: the write may have
    // landed, which is exactly when the key has to be reused.
    for (const status of [0, 408, 500, 502, 503, 504]) {
      expect(outcomeUnknown(error(status))).toBe(true);
    }
    expect(outcomeUnknown(new Error("not an ApiError"))).toBe(true);
  });
});
