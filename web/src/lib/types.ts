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

export interface AuthUser {
  id: string;
  username: string;
  displayName: string;
  role: "admin" | "manager" | "viewer" | "lead";
  mustChangePassword?: boolean;
  isMocked?: boolean;
}

export interface AuthState {
  user: AuthUser | null;
  status: "loading" | "authenticated" | "unauthenticated";
  isMocked: boolean;
  csrfToken: string | null;
}
