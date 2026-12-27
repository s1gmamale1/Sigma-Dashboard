export type ThemePreference = "system" | "light" | "dark";
export type ResolvedTheme = "light" | "dark";

export interface ApiErrorDetail {
  code: string;
  message: string;
  details?: Record<string, unknown>;
}

export interface ApiMeta {
  request_id?: string;
  timestamp?: string;
  [key: string]: unknown;
}

export interface ApiEnvelope<T> {
  data: T | null;
  meta?: ApiMeta | null;
  error?: ApiErrorDetail | null;
}

export type AreaKey = "home" | "team" | "performance" | "people" | "projects" | "administration";
export type AreaMap = Record<AreaKey, { read: boolean; write: boolean }>;

export interface AuthUser {
  areas?: AreaMap;
  id: string;
  username: string;
  displayName: string;
  /** The server's three roles (backend/app/permissions.py). There is no `lead`. */
  role: "admin" | "manager" | "viewer";
  mustChangePassword?: boolean;
  isMocked?: boolean;
}

/**
 * What the server itself has said about the session cookie, independent of
 * preview and route state. "unknown" is the starting point and the answer to
 * every outage: it is *not* evidence that no cookie exists.
 */
export type ServerSessionKnowledge = "confirmed-present" | "confirmed-absent" | "unknown";

export interface AuthState {
  user: AuthUser | null;
  /**
   * "unavailable" is settled-but-unknown: the check finished and told us
   * nothing. It is required to satisfy both "never stuck in loading after
   * settlement" and "never claim unauthenticated while a cookie may exist".
   * Frontend only — it changes no backend contract.
   */
  status: "loading" | "authenticated" | "unauthenticated" | "unavailable";
  isMocked: boolean;
  csrfToken: string | null;
  serverSession: ServerSessionKnowledge;
}
