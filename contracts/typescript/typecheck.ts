/**
 * Compile-time proof that `client.ts` really type-checks against `api.d.ts`.
 *
 * Nothing here runs. Each `@ts-expect-error` is an assertion that the line below it
 * **fails to compile**: `tsc` errors if the mistake stops being a mistake, so a client
 * that silently went back to `path: string` fails this file rather than passing it.
 * `contracts/typecheck.sh` compiles it; `contracts/check_drift.sh` runs that too.
 */

import {
  type ApiBinaryDownloadRoute,
  type ApiBinaryRequestBody,
  type ApiBinaryResponse,
  type ApiBinaryMethod,
  type ApiBinaryUploadRoute,
  type ApiData,
  type ApiJsonMethod,
  type ApiMethod,
  type ApiMultipartMethod,
  type ApiMultipartPostRoute,
  type ApiMultipartPutRoute,
  type ApiPathParams,
  type ApiQueryParams,
  type ApiRequestBody,
  type ApiRoute,
  PlatformClient,
  buildPath,
  buildQuery,
} from "./client";

const client = new PlatformClient("http://localhost:8000");

// --- The good cases compile, with the data type the snapshot declares. ------------

export async function reads() {
  const project = await client.get("/api/v1/platform/projects/{project_id}", {
    params: { project_id: 7 },
  });
  // Not `unknown`: the project detail's own fields are reachable and typed.
  const slug: string = project.data.slug;
  const authority: "admin" | "manager" | "member" | "none" = project.data.my_authority;
  const list = await client.get("/api/v1/platform/projects");
  const total: number = list.data.total;
  return { slug, authority, total };
}

export async function writes() {
  const created = await client.create("/api/v1/platform/projects", {
    body: { slug: "alpha", name: "Alpha", description: "" },
  });
  await client.update("/api/v1/platform/projects/{project_id}", {
    params: { project_id: created.data.id },
    body: { name: "Renamed" },
    ifMatch: created.etag ?? created.data.version,
  });
  // The W5 route: the link id is part of the path.
  await client.remove("/api/v1/platform/projects/{project_id}/repo-link/{repo_link_id}", {
    params: { project_id: created.data.id, repo_link_id: 1 },
    ifMatch: 1,
  });
  return created.data.id;
}

export async function queries() {
  // Every declared filter, with the types the snapshot gives them.
  const filtered = await client.get("/api/v1/platform/projects", {
    query: { status: "active", limit: 10, offset: 20 },
  });
  // An all-optional query may be omitted entirely.
  await client.get("/api/v1/platform/projects");
  // `date` is required on this route, so `query` is required with it.
  const daily = await client.get("/api/v1/reports/daily", { query: { date: "2026-12-28" } });
  // Path and query parameters compose on the same call.
  await client.get("/api/v1/platform/projects/{project_id}/tasks", {
    params: { project_id: 7 },
    query: { status: "in_review", committed: true, order: "review_age" },
  });
  return { total: filtered.data.total, daily: daily.data };
}

export async function binary() {
  const bytes = new Uint8Array([0x89, 0x50, 0x4e, 0x47]);
  const uploaded = await client.putBinary("/api/v1/platform/projects/{project_id}/icon", {
    params: { project_id: 7 },
    body: bytes,
    contentType: "image/png",
    ifMatch: 3,
  });
  // The upload still answers the JSON envelope, so `data` is typed from the snapshot.
  const iconVersion: number = uploaded.data.icon.version;
  const image = await client.getBinary("/api/v1/platform/projects/{project_id}/icon", {
    params: { project_id: 7 },
  });
  const raw: Uint8Array = image.data;
  // `DELETE /icon` is *not* binary — it is an ordinary enveloped write — so the JSON
  // wrapper must keep accepting it. Excluding the whole route would break this.
  const removed = await client.remove("/api/v1/platform/projects/{project_id}/icon", {
    params: { project_id: 7 },
    ifMatch: 4,
  });
  return {
    iconVersion,
    length: raw.length,
    contentType: image.contentType,
    deleted: removed.data.deleted,
  };
}

const DOCUMENTS_ROUTE = "/api/v1/platform/projects/{project_id}/documents";
const REVISIONS_ROUTE =
  "/api/v1/platform/projects/{project_id}/documents/{document_id}/revisions";

export async function multipart() {
  const bytes = new Uint8Array([0x25, 0x50, 0x44, 0x46]);
  // A create: `title` is a required text part, so `fields` is required with it.
  const created = await client.postMultipart(DOCUMENTS_ROUTE, {
    params: { project_id: 7 },
    fields: { title: "Statement of work", note: "first draft" },
    file: { data: bytes, filename: "sow.pdf", contentType: "application/pdf" },
  });
  // Still the JSON envelope, so `data` is typed from the snapshot.
  const revisionNo: number = created.data.document.latest_revision_no;

  // A revision upload: every text part is optional, so `fields` may be omitted whole.
  const replaced = await client.putMultipart(REVISIONS_ROUTE, {
    params: { project_id: 7, document_id: 3 },
    file: { data: bytes, filename: "sow.pdf", contentType: "application/pdf" },
    ifMatch: 4,
  });
  return { revisionNo, version: replaced.data.document.version };
}

// --- The mistakes must not compile. ------------------------------------------------

export async function mistakes() {
  // @ts-expect-error — a route that does not exist is not assignable to `ApiRoute`.
  await client.get("/api/v1/platform/projects/{project_id}/repo-links", { params: { project_id: 1 } });

  // @ts-expect-error — a plausible typo in a real route template.
  await client.get("/api/v1/platform/projects/{projectId}", { params: { projectId: 1 } });

  // @ts-expect-error — `POST` is not declared on the single-project route.
  await client.create("/api/v1/platform/projects/{project_id}", { params: { project_id: 1 }, body: {} });

  // @ts-expect-error — `DELETE` is not declared on the project collection.
  await client.remove("/api/v1/platform/projects", {});

  // @ts-expect-error — the path parameter is missing.
  await client.get("/api/v1/platform/projects/{project_id}");

  // @ts-expect-error — the path parameter is misnamed.
  await client.get("/api/v1/platform/projects/{project_id}", { params: { id: 1 } });

  // @ts-expect-error — `slug` is required on a project create.
  await client.create("/api/v1/platform/projects", { body: { name: "No slug" } });

  // @ts-expect-error — an unknown body field: the server's models are `StrictModel`.
  await client.create("/api/v1/platform/projects", { body: { slug: "a", name: "A", colour: "red" } });

  // @ts-expect-error — the old route was replaced by the id-scoped one.
  await client.remove("/api/v1/platform/projects/{project_id}/repo-link", { params: { project_id: 1 } });

  // @ts-expect-error — the low-level call is narrowed too, not just the wrappers.
  await client.request("post", "/api/v1/platform/projects/{project_id}", { params: { project_id: 1 } });

  // --- Query parameters ---

  // @ts-expect-error — an invented filter is not a declared query parameter.
  await client.get("/api/v1/platform/projects", { query: { colour: "red" } });

  // @ts-expect-error — `limit` is an integer, not a string.
  await client.get("/api/v1/platform/projects", { query: { limit: "10" } });

  await client.get("/api/v1/platform/projects/{project_id}/tasks", {
    params: { project_id: 1 },
    // @ts-expect-error — `order` is an enum; `due_date` is not one of its values.
    query: { order: "due_date" },
  });

  // @ts-expect-error — `date` is required on this route, so `query` cannot be omitted.
  await client.get("/api/v1/reports/daily");

  // @ts-expect-error — ...nor can the required parameter inside it.
  await client.get("/api/v1/reports/daily", { query: {} });

  await client.get("/api/v1/platform/projects/{project_id}", {
    params: { project_id: 1 },
    // @ts-expect-error — a route with no query parameters accepts none.
    query: { status: "active" },
  });

  // --- Binary routes ---

  // @ts-expect-error — `putBinary` refuses a route whose PUT takes no binary body.
  await client.putBinary("/api/v1/platform/projects", { body: new Uint8Array() });

  // @ts-expect-error — `getBinary` refuses a route that serves JSON.
  await client.getBinary("/api/v1/platform/projects", {});

  // @ts-expect-error — the body is required: an upload with no bytes is not a request.
  await client.putBinary("/api/v1/platform/projects/{project_id}/icon", { params: { project_id: 1 } });

  await client.putBinary("/api/v1/platform/projects/{project_id}/icon", {
    params: { project_id: 1 },
    body: new Uint8Array(),
    // @ts-expect-error — `image/gif` is not one of the declared media types.
    contentType: "image/gif",
  });

  await client.putBinary("/api/v1/platform/projects/{project_id}/icon", {
    params: { project_id: 1 },
    // @ts-expect-error — a JSON body is not raw bytes.
    body: { icon: "data:image/png;base64,..." },
  });

  // --- Multipart routes are not `putBinary` routes (I4) ---
  //
  // This call used to compile, and was the review's finding: the revision upload is
  // `multipart/form-data`, so `putBinary` would have sent the bare buffer under a
  // hand-written header with no `boundary` — a request no server can parse.

  // @ts-expect-error — `putBinary` takes raw bytes; this route takes parts.
  await client.putBinary(REVISIONS_ROUTE, {
    params: { project_id: 1, document_id: 2 },
    body: new Uint8Array(),
  });

  await client.putBinary("/api/v1/platform/projects/{project_id}/icon", {
    params: { project_id: 1 },
    body: new Uint8Array(),
    // @ts-expect-error — and `multipart/form-data` is not one of a raw upload's types.
    contentType: "multipart/form-data",
  });

  // @ts-expect-error — `postMultipart` refuses a route whose POST takes JSON.
  await client.postMultipart("/api/v1/platform/projects", {
    file: { data: new Uint8Array(), filename: "x", contentType: "text/plain" },
  });

  // @ts-expect-error — `putMultipart` refuses a route whose PUT takes raw bytes.
  await client.putMultipart("/api/v1/platform/projects/{project_id}/icon", {
    params: { project_id: 1 },
    file: { data: new Uint8Array(), filename: "x", contentType: "image/png" },
  });

  await client.postMultipart(DOCUMENTS_ROUTE, {
    params: { project_id: 1 },
    // @ts-expect-error — `title` is a required text part of a document create. The
    // directive sits on the property, not on the call: it suppresses only the next line.
    fields: { note: "no title" },
    file: { data: new Uint8Array(), filename: "x", contentType: "text/plain" },
  });

  // @ts-expect-error — the file part is required: an upload with no file is not one.
  await client.postMultipart(DOCUMENTS_ROUTE, {
    params: { project_id: 1 },
    fields: { title: "No file" },
  });

  await client.putMultipart(REVISIONS_ROUTE, {
    params: { project_id: 1, document_id: 2 },
    // @ts-expect-error — an invented text part is not in the declared body.
    fields: { summary: "not a declared part" },
    file: { data: new Uint8Array(), filename: "x", contentType: "text/plain" },
  });

  // --- The JSON methods must refuse the binary operations (the reciprocal rule) ---
  //
  // Dedicated binary helpers are only half the guarantee. Both calls below used to
  // compile: the first parses a successful PNG as JSON and throws `SyntaxError`, the
  // second sends no body at all for a body the server declares as required, because
  // `ApiRequestBody` only ever looks at `application/json`.

  // @ts-expect-error — the icon's GET serves `image/png`: use `getBinary`.
  await client.get("/api/v1/platform/projects/{project_id}/icon", { params: { project_id: 7 } });

  // @ts-expect-error — the icon's PUT takes raw bytes: use `putBinary`.
  await client.request("put", "/api/v1/platform/projects/{project_id}/icon", {
    params: { project_id: 7 },
    ifMatch: 3,
  });

  // @ts-expect-error — and the low-level call is narrowed on the download too.
  await client.request("get", "/api/v1/platform/projects/{project_id}/icon", {
    params: { project_id: 7 },
  });
}

// --- The exported type helpers resolve to real shapes, not `any`. ------------------

type ProjectRoute = "/api/v1/platform/projects/{project_id}";
type IconRoute = "/api/v1/platform/projects/{project_id}/icon";
export const assertions = {
  method: "get" satisfies ApiMethod<ProjectRoute>,
  params: { project_id: 1 } satisfies ApiPathParams<ProjectRoute, "get">,
  body: { name: "x" } satisfies ApiRequestBody<ProjectRoute, "patch">,
  // `data` is the unwrapped envelope payload.
  version: 1 satisfies ApiData<ProjectRoute, "get">["version"],
  route: "/api/v1/platform/projects" satisfies ApiRoute,
  url: buildPath("/api/v1/platform/projects/{project_id}", { project_id: 42 }),
  // The query helpers resolve to the declared parameters, optional and required.
  optionalQuery: { status: "active" } satisfies ApiQueryParams<"/api/v1/platform/projects", "get">,
  requiredQuery: { date: "2026-12-28" } satisfies ApiQueryParams<"/api/v1/reports/daily", "get">,
  query: buildQuery({ limit: 10, status: undefined }),
  // The binary helpers resolve to the media types the snapshot declares, and the route
  // unions contain the icon route — if the OpenAPI declaration were dropped these would
  // collapse to `never` and these four lines would stop compiling.
  uploadMedia: "image/png" satisfies ApiBinaryRequestBody<IconRoute, "put">,
  downloadMedia: "image/png" satisfies ApiBinaryResponse<IconRoute, "get">,
  uploadRoute: "/api/v1/platform/projects/{project_id}/icon" satisfies ApiBinaryUploadRoute,
  downloadRoute: "/api/v1/platform/projects/{project_id}/icon" satisfies ApiBinaryDownloadRoute,
  // The reciprocal: the icon's binary methods are gone from its JSON method set, and its
  // `delete` is still in it. These two lines are what keep the exclusion precise.
  iconJsonMethods: "delete" satisfies ApiJsonMethod<IconRoute>,
  iconBinaryMethods: ["get", "put"] satisfies ApiBinaryMethod<IconRoute>[],
  // The multipart unions hold exactly the two document uploads, and the revision upload
  // is *not* in the raw-byte upload union — which is finding I4 stated as a type.
  multipartPost: DOCUMENTS_ROUTE satisfies ApiMultipartPostRoute,
  multipartPut: REVISIONS_ROUTE satisfies ApiMultipartPutRoute,
  multipartMethods: ["put"] satisfies ApiMultipartMethod<typeof REVISIONS_ROUTE>[],
  // The icon route has no multipart operation at all, so its multipart method set is
  // empty — `never[]`, which only `[]` satisfies.
  iconHasNoMultipart: [] satisfies ApiMultipartMethod<IconRoute>[],
  // @ts-expect-error — and the exclusion stated directly: a multipart upload is not a
  // raw-byte one. If `ApiBinaryUploadRoute` ever readmitted it, this line would compile
  // and the assertion would fail.
  revisionIsNotARawUpload: REVISIONS_ROUTE satisfies ApiBinaryUploadRoute,
};
