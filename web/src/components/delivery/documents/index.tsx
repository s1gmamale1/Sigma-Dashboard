/**
 * The Documents tab, as the router sees it.
 *
 * This module is the **lazy boundary**: `router.tsx` reaches it through
 * `React.lazy`, so neither screen, neither dialog, nor the §11 copy table is in
 * the chunk the app boots from — a visitor who never opens a project's documents
 * never downloads them. Everything the tab needs that is *also* used elsewhere
 * (the delivery transport, the write hook, the shared dialog) stays in the main
 * chunk, which is what keeps the split from duplicating code.
 *
 * `React.lazy` wants a module whose `default` is a component, so `router.tsx`
 * maps each adapter onto one: both `lazy()` calls name the *same* dynamic
 * import, which is one chunk and one network request — the second resolves from
 * the module cache.
 *
 * Route adapters follow the Work tab's shape exactly: the workspace shell parses
 * `:projectId` once and hands the number down through the outlet, so a screen
 * that takes the number cannot send `/projects/NaN`; a `:documentId` that is not
 * a record id is answered here with the generic not-found and **no request at
 * all**, because asking would only get the same 404 back (§1.2).
 */
import { useParams } from "react-router-dom";

import NotFoundPage from "../../../routes/NotFoundPage";
import { parseRecordId } from "../../../lib/deliveryApi";
import { useWorkspaceContext } from "../project";
import { DocumentRecord } from "./DocumentRecord";
import { ProjectDocuments } from "./DocumentsList";

export { ProjectDocuments } from "./DocumentsList";
export { DocumentRecord } from "./DocumentRecord";
export { DOWNLOAD_FAILURE_MESSAGE, documentMessage, documentReadMessage } from "./errors";

export function ProjectDocumentsRoute() {
  return <ProjectDocuments projectId={useWorkspaceContext().projectId} />;
}

export function DocumentRecordRoute() {
  const projectId = useWorkspaceContext().projectId;
  const documentId = parseRecordId(useParams().documentId);
  if (documentId === null) return <NotFoundPage />;
  return <DocumentRecord projectId={projectId} documentId={documentId} />;
}
