/**
 * Safe post-login redirect target.
 *
 * `next` comes from the URL, so it is attacker-controlled. Only a same-origin
 * relative path is accepted: it must start with a single "/", must not start
 * with "//" or "/\\" (protocol-relative), must not contain a backslash or
 * control characters, and must resolve to this origin. Anything else falls
 * back to "/".
 */
export function safeNextPath(raw: string | null | undefined): string {
  if (!raw) return "/";
  if (!raw.startsWith("/")) return "/";
  if (raw.startsWith("//") || raw.startsWith("/\\")) return "/";
  // eslint-disable-next-line no-control-regex
  if (/[\\\u0000-\u001f\u007f]/.test(raw)) return "/";
  try {
    const base = "http://sigma.invalid";
    const url = new URL(raw, base);
    if (url.origin !== base) return "/";
    if (url.pathname.startsWith("//")) return "/";
    if (url.pathname === "/login" || url.pathname.startsWith("/login/")) return "/";
    return `${url.pathname}${url.search}${url.hash}`;
  } catch {
    return "/";
  }
}

/** Build the /login URL that remembers where the visitor was heading. */
export function loginPathFor(pathname: string, search = "", hash = ""): string {
  const target = safeNextPath(`${pathname}${search}${hash}`);
  return target === "/" ? "/login" : `/login?next=${encodeURIComponent(target)}`;
}
