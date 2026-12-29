/**
 * Runtime proof of what `client.ts` puts on the wire.
 *
 * `typecheck.ts` is the compile-time half: it proves the *types* still line up with
 * `api.d.ts`. It cannot prove that a typed `query` is actually serialized, that an image
 * is uploaded as bytes rather than JSON, that a document upload goes out as real
 * multipart parts under a boundary the client did not invent, or that a fetched image
 * comes back as bytes — those are runtime behaviour, and a client that type-checked
 * perfectly while sending `[object Object]` would have passed every earlier gate.
 *
 * So this file *runs*, against a fake `fetch` that records the URL, method, headers and
 * body it was handed and answers with a `Response` the client has to interpret. No
 * server, no network, no test framework: `contracts/typecheck.sh` compiles it and runs
 * it with `node`, and a failed assertion exits non-zero with the reason.
 */

import { ApiError, PlatformClient } from "./client";

// `types: []` keeps `@types/node` out of the program on purpose — the client must not
// depend on a node runtime. This is the one node global the harness itself needs.
declare const process: { exitCode: number | undefined };

interface Call {
  url: string;
  method: string;
  headers: Record<string, string>;
  body: unknown;
}

/** The fake `fetch`: records every call, answers with whatever the case queued. */
function recorder(respond: (call: Call) => Response) {
  const calls: Call[] = [];
  const impl = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const headers: Record<string, string> = {};
    for (const [name, value] of Object.entries((init?.headers ?? {}) as Record<string, string>)) {
      headers[name] = value;
    }
    const call: Call = {
      url: String(input),
      method: init?.method ?? "GET",
      headers,
      body: init?.body,
    };
    calls.push(call);
    return respond(call);
  };
  return { calls, impl: impl as unknown as typeof fetch };
}

function jsonEnvelope(data: unknown, status = 200, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify({ data, meta: {}, error: null }), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

function jsonError(status: number, code: string, message: string): Response {
  return new Response(
    JSON.stringify({ data: null, meta: {}, error: { code, message, details: {} } }),
    { status, headers: { "Content-Type": "application/json" } },
  );
}

const failures: string[] = [];
let checks = 0;

function check(what: string, condition: boolean, detail?: string): void {
  checks += 1;
  if (!condition) failures.push(detail === undefined ? what : `${what} — ${detail}`);
}

function equal(what: string, actual: unknown, expected: unknown): void {
  check(what, actual === expected, `expected ${String(expected)}, got ${String(actual)}`);
}

// --- 1. Query parameters are serialized, and `undefined`/`null` are skipped. --------

async function optionalQueryIsSerialized() {
  const fake = recorder(() => jsonEnvelope({ items: [], total: 0, limit: 50, offset: 0 }));
  const client = new PlatformClient("http://api.test", fake.impl);
  await client.get("/api/v1/platform/projects", {
    query: { status: "active", limit: 10, offset: undefined },
  });
  equal(
    "an optional query is appended, skipping undefined",
    fake.calls[0]?.url,
    "http://api.test/api/v1/platform/projects?status=active&limit=10",
  );
}

async function nullIsSkippedToo() {
  const fake = recorder(() => jsonEnvelope({ items: [], total: 0, limit: 50, offset: 0 }));
  const client = new PlatformClient("http://api.test", fake.impl);
  // `null` is how the generated type spells "no filter"; sending `?status=null` would
  // fail the route's own `^(active|archived)$` pattern with a 422.
  await client.get("/api/v1/platform/projects", { query: { status: null, limit: 1 } });
  equal(
    "a null query value is omitted rather than stringified",
    fake.calls[0]?.url,
    "http://api.test/api/v1/platform/projects?limit=1",
  );
}

async function noQueryMeansNoQuestionMark() {
  const fake = recorder(() => jsonEnvelope({ items: [], total: 0, limit: 50, offset: 0 }));
  const client = new PlatformClient("http://api.test", fake.impl);
  await client.get("/api/v1/platform/projects");
  equal(
    "an omitted query leaves the URL untouched",
    fake.calls[0]?.url,
    "http://api.test/api/v1/platform/projects",
  );
}

async function queryValuesAreEncoded() {
  const fake = recorder(() => jsonEnvelope({ items: [], total: 0, limit: 50, offset: 0 }));
  const client = new PlatformClient("http://api.test", fake.impl);
  // A value can never introduce a second parameter or a new path segment.
  await client.get("/api/v1/platform/projects", { query: { status: "a b&limit=99" } });
  equal(
    "a query value is encoded, so it cannot inject another parameter",
    fake.calls[0]?.url,
    "http://api.test/api/v1/platform/projects?status=a+b%26limit%3D99",
  );
}

async function requiredQueryRidesAlongsidePathParams() {
  const fake = recorder(() => jsonEnvelope({ items: [], total: 0, limit: 50, offset: 0 }));
  const client = new PlatformClient("http://api.test", fake.impl);
  await client.get("/api/v1/platform/projects/{project_id}/tasks", {
    params: { project_id: 7 },
    query: { status: "in_review", committed: true, milestone_id: 4 },
  });
  equal(
    "path parameters and query parameters compose",
    fake.calls[0]?.url,
    "http://api.test/api/v1/platform/projects/7/tasks?status=in_review&committed=true&milestone_id=4",
  );
}

async function aRequiredQueryIsSent() {
  const fake = recorder(() => jsonEnvelope({ day: "2026-12-28", reports: [] }));
  const client = new PlatformClient("", fake.impl);
  // `/api/v1/reports/daily` declares `date` as required, so the compiler demands it
  // (see `typecheck.ts`) and the client has to put it on the wire.
  await client.get("/api/v1/reports/daily", { query: { date: "2026-12-28" } });
  equal("a required query parameter is sent", fake.calls[0]?.url, "/api/v1/reports/daily?date=2026-12-28");
}

// --- 2. The icon upload sends raw bytes. -------------------------------------------

const ICON_ROUTE = "/api/v1/platform/projects/{project_id}/icon";
const PNG_MAGIC = new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);

async function binaryUploadSendsBytesAsIs() {
  const fake = recorder(() =>
    jsonEnvelope(
      { icon: { version: 2, sha256: "ab", byte_size: 8 }, project: { id: 7, version: 4 } },
      200,
      { ETag: '"4"' },
    ),
  );
  const client = new PlatformClient("http://api.test", fake.impl, "csrf-token-1");
  const result = await client.putBinary(ICON_ROUTE, {
    params: { project_id: 7 },
    body: PNG_MAGIC,
    contentType: "image/png",
    ifMatch: 3,
    idempotencyKey: "key-1",
  });

  const call = fake.calls[0];
  equal("the upload is a PUT", call?.method, "PUT");
  equal("the path parameter is substituted", call?.url, "http://api.test/api/v1/platform/projects/7/icon");
  equal("the declared media type is sent", call?.headers["Content-Type"], "image/png");
  equal("the bytes are handed to fetch untouched", call?.body, PNG_MAGIC);
  check(
    "the body is not JSON-stringified",
    typeof call?.body !== "string",
    `body came through as ${typeof call?.body}`,
  );
  equal("If-Match is a quoted integer", call?.headers["If-Match"], '"3"');
  equal("the caller's idempotency key is used", call?.headers["Idempotency-Key"], "key-1");
  equal("CSRF is echoed on the unsafe method", call?.headers["X-CSRF-Token"], "csrf-token-1");
  equal("the JSON envelope is still unwrapped", result.etag, '"4"');
  equal("the response data is the envelope's data", (result.data as { icon: { version: number } }).icon.version, 2);
}

async function binaryUploadAlwaysCarriesAnIdempotencyKey() {
  const fake = recorder(() => jsonEnvelope({ icon: {}, project: {} }));
  const client = new PlatformClient("", fake.impl, "csrf");
  // The route declares `idempotency="required"`: a keyless request is refused, so the
  // client generates one rather than letting the caller forget.
  await client.putBinary(ICON_ROUTE, { params: { project_id: 7 }, body: PNG_MAGIC });
  const key = fake.calls[0]?.headers["Idempotency-Key"];
  check("an Idempotency-Key is generated when none is given", typeof key === "string" && key.length > 0, String(key));
}

async function binaryUploadErrorsAreTheJsonEnvelope() {
  const fake = recorder(() => jsonError(413, "ICON_TOO_LARGE", "The icon upload is larger than the 2 MiB limit."));
  const client = new PlatformClient("", fake.impl, "csrf");
  let caught: unknown;
  try {
    await client.putBinary(ICON_ROUTE, { params: { project_id: 7 }, body: PNG_MAGIC });
  } catch (error) {
    caught = error;
  }
  check("an upload refusal is an ApiError", caught instanceof ApiError, String(caught));
  if (caught instanceof ApiError) {
    equal("the coded error survives the binary path", caught.code, "ICON_TOO_LARGE");
    equal("so does the status", caught.status, 413);
  }
}

// --- 3. The icon download returns bytes. -------------------------------------------

async function binaryDownloadReturnsBytes() {
  const served = new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x01, 0x02, 0x03]);
  const fake = recorder(
    () =>
      new Response(served, {
        status: 200,
        headers: { "Content-Type": "image/png", ETag: '"9"', "Cache-Control": "no-store" },
      }),
  );
  const client = new PlatformClient("http://api.test", fake.impl);
  const image = await client.getBinary(ICON_ROUTE, { params: { project_id: 7 } });

  equal("the download is a GET", fake.calls[0]?.method, "GET");
  equal("the image is returned as bytes", image.data.constructor.name, "Uint8Array");
  equal("every byte survives", image.data.length, served.length);
  check(
    "the bytes are the ones served",
    served.every((byte, index) => image.data[index] === byte),
    Array.from(image.data).join(","),
  );
  equal("the served media type is reported", image.contentType, "image/png");
  equal("the project version comes back as an ETag", image.etag, '"9"');
}

async function binaryDownloadErrorsAreTheJsonEnvelope() {
  const fake = recorder(() => jsonError(404, "HTTP_ERROR", "Not found"));
  const client = new PlatformClient("", fake.impl);
  let caught: unknown;
  try {
    await client.getBinary(ICON_ROUTE, { params: { project_id: 7 } });
  } catch (error) {
    caught = error;
  }
  check("a download refusal is an ApiError", caught instanceof ApiError, String(caught));
  if (caught instanceof ApiError) {
    // The generic 404 keeps `HTTP_ERROR`: no access and no icon are one response.
    equal("the generic refusal is parsed from the envelope", caught.code, "HTTP_ERROR");
    equal("and keeps its status", caught.status, 404);
  }
}

async function aNonEnvelopeRefusalStillSurfaces() {
  const fake = recorder(() => new Response("<html>gateway</html>", { status: 502, statusText: "Bad Gateway" }));
  const client = new PlatformClient("", fake.impl);
  let caught: unknown;
  try {
    await client.getBinary(ICON_ROUTE, { params: { project_id: 7 } });
  } catch (error) {
    caught = error;
  }
  check("a non-JSON refusal is still an ApiError", caught instanceof ApiError, String(caught));
  if (caught instanceof ApiError) equal("it falls back to HTTP_ERROR", caught.code, "HTTP_ERROR");
}

// --- 4. The JSON methods refuse a binary operation before sending anything. --------

async function theJsonClientRefusesABinaryOperation() {
  const fake = recorder(() => jsonEnvelope(null));
  const client = new PlatformClient("", fake.impl);
  // The compile-time exclusion is the real guard (`typecheck.ts` asserts both of the
  // reviewed calls fail to compile); this is the same refusal for a caller that arrived
  // through a cast or plain JavaScript. A successful PNG reaching `response.json()`
  // throws a bare `SyntaxError` that names neither the route nor the fix.
  const escaped = client as unknown as {
    get(path: string, options: unknown): Promise<unknown>;
    request(method: string, path: string, options: unknown): Promise<unknown>;
  };

  for (const [what, call] of [
    ["get", () => escaped.get(ICON_ROUTE, { params: { project_id: 7 } })],
    ["request put", () => escaped.request("put", ICON_ROUTE, { params: { project_id: 7 } })],
  ] as const) {
    let caught: unknown;
    try {
      await call();
    } catch (error) {
      caught = error;
    }
    check(`the JSON client refuses ${what} on a binary route`, caught instanceof Error, String(caught));
    check(
      `the refusal of ${what} names the fix`,
      caught instanceof Error && caught.message.includes("putBinary()/getBinary()"),
      caught instanceof Error ? caught.message : String(caught),
    );
  }
  // The point of refusing *before* sending: nothing reached the network.
  equal("nothing was sent", fake.calls.length, 0);
}

async function theJsonClientStillServesTheIconDelete() {
  const fake = recorder(() => jsonEnvelope({ deleted: true }, 200, { ETag: '"5"' }));
  const client = new PlatformClient("", fake.impl, "csrf");
  // Only the icon's GET and PUT move bytes. Refusing the whole *route* would break this.
  const removed = await client.remove(ICON_ROUTE, { params: { project_id: 7 }, ifMatch: 4 });
  equal("the icon delete is an ordinary enveloped write", removed.data.deleted, true);
  equal("and it is sent", fake.calls[0]?.method, "DELETE");
}

// --- 5. The document uploads send a real multipart body. ---------------------------

const DOCUMENTS_ROUTE = "/api/v1/platform/projects/{project_id}/documents";
const REVISIONS_ROUTE = "/api/v1/platform/projects/{project_id}/documents/{document_id}/revisions";
const PDF_MAGIC = new Uint8Array([0x25, 0x50, 0x44, 0x46, 0x2d, 0x31, 0x2e, 0x37]);

/** One part of a recorded `FormData`, read back without depending on `File`. */
interface RecordedPart {
  name?: string;
  type?: string;
  size?: number;
  arrayBuffer?: () => Promise<ArrayBuffer>;
}

function formPart(body: unknown, field: string): RecordedPart | string | null {
  if (!(body instanceof FormData)) return null;
  return body.get(field) as unknown as RecordedPart | string | null;
}

async function theRevisionUploadSendsAMultipartBody() {
  const fake = recorder(() =>
    jsonEnvelope({ document: { id: 3, version: 5, latest_revision_no: 2 } }, 200, { ETag: '"5"' }),
  );
  const client = new PlatformClient("http://api.test", fake.impl, "csrf-token-2");
  const result = await client.putMultipart(REVISIONS_ROUTE, {
    params: { project_id: 7, document_id: 3 },
    fields: { note: "second draft" },
    file: { data: PDF_MAGIC, filename: "sow.pdf", contentType: "application/pdf" },
    ifMatch: 4,
    idempotencyKey: "key-rev-1",
  });

  const call = fake.calls[0];
  equal("the revision upload is a PUT", call?.method, "PUT");
  equal(
    "both path parameters are substituted",
    call?.url,
    "http://api.test/api/v1/platform/projects/7/documents/3/revisions",
  );
  // The finding, as an assertion: a `multipart/form-data` header written by the client
  // carries no `boundary`, so the only correct value is none at all — `fetch` writes it
  // from the `FormData` it was handed.
  check(
    "no Content-Type header is set, so fetch supplies the boundary",
    call?.headers["Content-Type"] === undefined,
    String(call?.headers["Content-Type"]),
  );
  check("the body is a FormData, not a buffer or a string", call?.body instanceof FormData, typeof call?.body);
  equal("the text part is sent as a part", formPart(call?.body, "note"), "second draft");
  const file = formPart(call?.body, "file");
  check("the file is a part, not a field", typeof file === "object" && file !== null, String(file));
  if (typeof file === "object" && file !== null) {
    equal("the part carries the filename", file.name, "sow.pdf");
    // The server reads this to pick the size cap *before* it consumes the part's body.
    equal("the part carries its own declared media type", file.type, "application/pdf");
    equal("every byte is in the part", file.size, PDF_MAGIC.length);
    const bytes = new Uint8Array((await file.arrayBuffer?.()) ?? new ArrayBuffer(0));
    check(
      "the bytes are the ones handed in",
      PDF_MAGIC.every((byte, index) => bytes[index] === byte),
      Array.from(bytes).join(","),
    );
  }
  equal("If-Match is a quoted integer", call?.headers["If-Match"], '"4"');
  equal("the caller's idempotency key is used", call?.headers["Idempotency-Key"], "key-rev-1");
  equal("CSRF is echoed", call?.headers["X-CSRF-Token"], "csrf-token-2");
  equal("the JSON envelope is still unwrapped", result.etag, '"5"');
}

async function theDocumentCreateSendsItsTitleAsAPart() {
  const fake = recorder(() => jsonEnvelope({ document: { id: 3, version: 1, latest_revision_no: 1 } }, 201));
  const client = new PlatformClient("", fake.impl, "csrf");
  // No explicit key: both upload routes declare `idempotency="required"`, so the helper
  // generates one rather than letting the caller send a request the server refuses.
  await client.postMultipart(DOCUMENTS_ROUTE, {
    params: { project_id: 7 },
    fields: { title: "Statement of work", note: "first draft" },
    file: { data: PDF_MAGIC, filename: "sow.pdf", contentType: "application/pdf" },
  });

  const call = fake.calls[0];
  equal("the create is a POST", call?.method, "POST");
  equal("to the collection route", call?.url, "/api/v1/platform/projects/7/documents");
  equal("the required text part is sent", formPart(call?.body, "title"), "Statement of work");
  equal("...alongside the optional one", formPart(call?.body, "note"), "first draft");
  check(
    "no Content-Type header is set here either",
    call?.headers["Content-Type"] === undefined,
    String(call?.headers["Content-Type"]),
  );
  const key = call?.headers["Idempotency-Key"];
  check("an Idempotency-Key is generated", typeof key === "string" && key.length > 0, String(key));
}

async function anOmittedFieldsObjectSendsOnlyTheFile() {
  const fake = recorder(() => jsonEnvelope({ document: { id: 3, version: 2 } }));
  const client = new PlatformClient("", fake.impl, "csrf");
  // Every text part of a revision upload is optional, so `fields` may be left out whole.
  await client.putMultipart(REVISIONS_ROUTE, {
    params: { project_id: 7, document_id: 3 },
    file: { data: PDF_MAGIC, filename: "sow.pdf", contentType: "application/pdf" },
    ifMatch: 4,
  });
  equal("an omitted note sends no note part", formPart(fake.calls[0]?.body, "note"), null);
  check("the file part is still there", typeof formPart(fake.calls[0]?.body, "file") === "object");
}

async function putBinaryRefusesAMultipartRoute() {
  const fake = recorder(() => jsonEnvelope(null));
  const client = new PlatformClient("", fake.impl, "csrf");
  // The type exclusion is the real guard (`typecheck.ts` asserts this call does not
  // compile); this is the same refusal for a caller that arrived through a cast. Before
  // the fix the request went out with a hand-written `multipart/form-data` header, no
  // boundary and an unframed body.
  const escaped = client as unknown as {
    putBinary(path: string, options: unknown): Promise<unknown>;
  };
  let caught: unknown;
  try {
    await escaped.putBinary(REVISIONS_ROUTE, {
      params: { project_id: 7, document_id: 3 },
      body: PDF_MAGIC,
      contentType: "multipart/form-data",
    });
  } catch (error) {
    caught = error;
  }
  check("putBinary refuses a multipart route", caught instanceof Error, String(caught));
  check(
    "the refusal names putMultipart",
    caught instanceof Error && caught.message.includes("putMultipart()"),
    caught instanceof Error ? caught.message : String(caught),
  );
  equal("nothing was sent", fake.calls.length, 0);
}

async function theJsonClientNamesTheMultipartHelper() {
  const fake = recorder(() => jsonEnvelope(null));
  const client = new PlatformClient("", fake.impl, "csrf");
  const escaped = client as unknown as {
    request(method: string, path: string, options: unknown): Promise<unknown>;
    create(path: string, options: unknown): Promise<unknown>;
  };
  for (const [what, call] of [
    ["put revisions", () => escaped.request("put", REVISIONS_ROUTE, { params: { project_id: 7, document_id: 3 } })],
    ["post documents", () => escaped.create(DOCUMENTS_ROUTE, { params: { project_id: 7 } })],
  ] as const) {
    let caught: unknown;
    try {
      await call();
    } catch (error) {
      caught = error;
    }
    check(`the JSON client refuses ${what}`, caught instanceof Error, String(caught));
    // Not "use putBinary()": for a multipart route that advice is the bug.
    check(
      `the refusal of ${what} names the multipart helpers`,
      caught instanceof Error && caught.message.includes("postMultipart()/putMultipart()"),
      caught instanceof Error ? caught.message : String(caught),
    );
  }
  equal("nothing was sent", fake.calls.length, 0);
}

// --- 6. A generic PUT gets no automatic Idempotency-Key. ---------------------------

/** A JSON route that does not exist in the snapshot.
 *
 *  Deliberately synthetic. The claim under test is that key generation is decided by the
 *  *operation's* declared idempotency and never by the verb, so the case has to drive a
 *  `PUT` the client has no special knowledge of — the only `PUT` in the snapshot today is
 *  the icon's binary upload, and the JSON client refuses that route outright (the case
 *  above proves it), so reusing it here could only ever exercise the refusal. */
const SYNTHETIC_JSON_PUT_ROUTE = "/api/v1/platform/synthetic/{thing_id}";

async function aGenericPutDoesNotGenerateAnIdempotencyKey() {
  const fake = recorder(() => jsonEnvelope({ name: "x" }));
  const client = new PlatformClient("", fake.impl, "csrf");
  // `putBinary` generates a key because `PUT /icon` declares `idempotency="required"`.
  // Reading that off the *verb* would hand a key to every future PUT route as well, and
  // a key the caller never chose cannot be reused to retry safely.
  const escaped = client as unknown as {
    request(method: string, path: string, options: unknown): Promise<unknown>;
  };
  await escaped.request("put", SYNTHETIC_JSON_PUT_ROUTE, {
    params: { thing_id: 7 },
    body: { name: "x" },
    ifMatch: 4,
  });
  // Asserted first: without these the case could pass while sending something else
  // entirely — which is exactly how it passed while sending a DELETE.
  equal("a generic PUT really was sent", fake.calls[0]?.method, "PUT");
  equal("...to the synthetic route", fake.calls[0]?.url, "/api/v1/platform/synthetic/7");
  equal("...carrying its JSON body", fake.calls[0]?.body, JSON.stringify({ name: "x" }));
  equal("...and the quoted validator", fake.calls[0]?.headers["If-Match"], '"4"');
  check(
    "a generic PUT sends no generated key",
    fake.calls[0]?.headers["Idempotency-Key"] === undefined,
    String(fake.calls[0]?.headers["Idempotency-Key"]),
  );

  // DELETE, the other non-create write, is the same rule through the same branch.
  const removal = recorder(() => jsonEnvelope({ deleted: true }));
  const deleter = new PlatformClient("", removal.impl, "csrf");
  await deleter.remove(ICON_ROUTE, { params: { project_id: 7 }, ifMatch: 4 });
  equal("the delete was sent", removal.calls[0]?.method, "DELETE");
  check(
    "a non-create write sends no generated key either",
    removal.calls[0]?.headers["Idempotency-Key"] === undefined,
    String(removal.calls[0]?.headers["Idempotency-Key"]),
  );

  // A caller's own key is still forwarded, on any method.
  const second = recorder(() => jsonEnvelope({ deleted: true }));
  const client2 = new PlatformClient("", second.impl, "csrf");
  await client2.remove(ICON_ROUTE, { params: { project_id: 7 }, ifMatch: 4, idempotencyKey: "k" });
  equal("an explicit key is forwarded", second.calls[0]?.headers["Idempotency-Key"], "k");
  const third = recorder(() => jsonEnvelope({ name: "x" }));
  const client3 = new PlatformClient("", third.impl, "csrf");
  await (client3 as unknown as typeof escaped).request("put", SYNTHETIC_JSON_PUT_ROUTE, {
    params: { thing_id: 7 },
    body: { name: "x" },
    idempotencyKey: "pk",
  });
  equal("...on a generic PUT too", third.calls[0]?.headers["Idempotency-Key"], "pk");
}

const CASES = [
  optionalQueryIsSerialized,
  nullIsSkippedToo,
  noQueryMeansNoQuestionMark,
  queryValuesAreEncoded,
  requiredQueryRidesAlongsidePathParams,
  aRequiredQueryIsSent,
  binaryUploadSendsBytesAsIs,
  binaryUploadAlwaysCarriesAnIdempotencyKey,
  binaryUploadErrorsAreTheJsonEnvelope,
  binaryDownloadReturnsBytes,
  binaryDownloadErrorsAreTheJsonEnvelope,
  aNonEnvelopeRefusalStillSurfaces,
  theJsonClientRefusesABinaryOperation,
  theJsonClientStillServesTheIconDelete,
  theRevisionUploadSendsAMultipartBody,
  theDocumentCreateSendsItsTitleAsAPart,
  anOmittedFieldsObjectSendsOnlyTheFile,
  putBinaryRefusesAMultipartRoute,
  theJsonClientNamesTheMultipartHelper,
  aGenericPutDoesNotGenerateAnIdempotencyKey,
];

async function main(): Promise<void> {
  for (const run of CASES) {
    try {
      await run();
    } catch (error) {
      failures.push(`${run.name} threw: ${String(error)}`);
    }
  }
  // A traversal that silently stopped running cases would otherwise "pass".
  if (checks < 70) failures.push(`only ${checks} assertions ran — the harness did not execute`);
  if (failures.length > 0) {
    for (const failure of failures) console.error(`FAIL ${failure}`);
    console.error(`${failures.length} of ${checks} client runtime assertions failed`);
    process.exitCode = 1;
    return;
  }
  console.log(`client runtime test: ${checks} assertions over ${CASES.length} cases passed`);
}

void main();
