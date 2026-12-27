/**
 * Compile-time proof that `client.ts` really type-checks against `api.d.ts`.
 *
 * Nothing here runs. Each `@ts-expect-error` is an assertion that the line below it
 * **fails to compile**: `tsc` errors if the mistake stops being a mistake, so a client
 * that silently went back to `path: string` fails this file rather than passing it.
 * `contracts/typecheck.sh` compiles it; `contracts/check_drift.sh` runs that too.
 */

import {
  type ApiData,
  type ApiMethod,
  type ApiPathParams,
  type ApiRequestBody,
  type ApiRoute,
  PlatformClient,
  buildPath,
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
}

// --- The exported type helpers resolve to real shapes, not `any`. ------------------

type ProjectRoute = "/api/v1/platform/projects/{project_id}";
export const assertions = {
  method: "get" satisfies ApiMethod<ProjectRoute>,
  params: { project_id: 1 } satisfies ApiPathParams<ProjectRoute, "get">,
  body: { name: "x" } satisfies ApiRequestBody<ProjectRoute, "patch">,
  // `data` is the unwrapped envelope payload.
  version: 1 satisfies ApiData<ProjectRoute, "get">["version"],
  route: "/api/v1/platform/projects" satisfies ApiRoute,
  url: buildPath("/api/v1/platform/projects/{project_id}", { project_id: 42 }),
};
