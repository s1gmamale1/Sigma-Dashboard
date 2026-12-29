/**
 * Every read family that keys its query cache through `useScopedQuery`.
 *
 * A namespace is the first member of every cache key in a family, so it is also
 * the handle everything that acts on a *whole* family uses: a 401 buries one
 * namespace, and the tab-return revalidation re-asks one namespace's mounted
 * reads. The list lived nowhere before — `"w3"` was written as a literal in
 * `w3Api.ts` and `"w5"` in `deliveryApi.ts`, and the foreground revalidation in
 * `auth.tsx` knew only the first of them. A session revoked while the tab was in
 * the background was then re-checked on return, while the delivery records read
 * under it were never re-asked and stayed on screen.
 *
 * It lives in a leaf module of its own, imported by `w3Api.ts`, `deliveryApi.ts`
 * and `auth.tsx` alike: `w3Api` already imports `auth`, so the registry cannot
 * live in either of them without a cycle.
 *
 * Adding a read family means adding its namespace here. `ReadNamespace` is what
 * makes that a compile error rather than a silent omission: `useScopedQuery`
 * takes this type, so a family invented with an unregistered string does not
 * build, and every consumer that iterates `READ_NAMESPACES` picks the new family
 * up without being edited.
 */
export const READ_NAMESPACES = ["w3", "w5"] as const;

export type ReadNamespace = (typeof READ_NAMESPACES)[number];
