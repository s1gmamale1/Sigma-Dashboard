import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from "react";
import type { ReactNode } from "react";

import type { ResolvedTheme, ThemePreference } from "../lib/types";

/**
 * The only thing this app keeps in localStorage. It holds a UI preference and
 * nothing else — session and CSRF material stay with the auth layer, never
 * here.
 */
export const THEME_STORAGE_KEY = "sigma-ui-theme";

interface ThemeContextValue {
  /** What the person chose: follow the OS, or pin one theme. */
  preference: ThemePreference;
  /** What is actually painted right now. */
  resolvedTheme: ResolvedTheme;
  setPreference: (preference: ThemePreference) => void;
  /** Pin the opposite of what is painted right now. */
  toggleTheme: () => void;
}

/* Exported so a decorative consumer (the bubble field) can read the resolved
   theme where there is one and fall back to the stylesheet's own "auto"
   resolution where there is not — the login and not-found screens render
   outside the shell, and a decoration may not require a provider. */
export const ThemeContext = createContext<ThemeContextValue | null>(null);

const DARK_QUERY = "(prefers-color-scheme: dark)";

function isPreference(value: unknown): value is ThemePreference {
  return value === "system" || value === "light" || value === "dark";
}

function readStoredPreference(): ThemePreference {
  try {
    const stored = window.localStorage.getItem(THEME_STORAGE_KEY);
    return isPreference(stored) ? stored : "system";
  } catch {
    // Storage can be blocked (private mode, embedded contexts). Falling back to
    // the OS preference is the right answer, not an error worth surfacing.
    return "system";
  }
}

/** jsdom and SSR have no matchMedia; light is the sheet's default. */
function readSystemTheme(): ResolvedTheme {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
    return "light";
  }
  return window.matchMedia(DARK_QUERY).matches ? "dark" : "light";
}

export function ThemeProvider({ children }: { children: ReactNode }) {
  const [preference, setPreferenceState] =
    useState<ThemePreference>(readStoredPreference);
  const [systemTheme, setSystemTheme] = useState<ResolvedTheme>(readSystemTheme);

  // Keep following the OS for as long as the preference is "system".
  useEffect(() => {
    if (typeof window.matchMedia !== "function") return;
    const query = window.matchMedia(DARK_QUERY);
    // jsdom's MediaQueryList is a stub without the event target methods.
    if (typeof query.addEventListener !== "function") return;
    const onChange = (event: MediaQueryListEvent) => {
      setSystemTheme(event.matches ? "dark" : "light");
    };
    query.addEventListener("change", onChange);
    return () => query.removeEventListener("change", onChange);
  }, []);

  const resolvedTheme: ResolvedTheme =
    preference === "system" ? systemTheme : preference;

  /* tokens.css keys dark off [data-theme="dark"] on the root. index.html sets
     the attribute synchronously before the first paint, so this effect is what
     keeps it true afterwards — a preference change, or the OS flipping under a
     "system" preference. Writing only on a difference matters: setting the
     same value still invalidates style for the whole document, which is the
     post-mount restyle the bootstrap exists to avoid. */
  useEffect(() => {
    if (document.documentElement.getAttribute("data-theme") !== resolvedTheme) {
      document.documentElement.setAttribute("data-theme", resolvedTheme);
    }
  }, [resolvedTheme]);

  const setPreference = useCallback((next: ThemePreference) => {
    setPreferenceState(next);
    try {
      window.localStorage.setItem(THEME_STORAGE_KEY, next);
    } catch {
      // Same as above: a blocked store costs the preference, not the session.
    }
  }, []);

  const toggleTheme = useCallback(() => {
    setPreference(resolvedTheme === "dark" ? "light" : "dark");
  }, [resolvedTheme, setPreference]);

  const value = useMemo<ThemeContextValue>(
    () => ({ preference, resolvedTheme, setPreference, toggleTheme }),
    [preference, resolvedTheme, setPreference, toggleTheme],
  );

  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>;
}

export function useTheme(): ThemeContextValue {
  const context = useContext(ThemeContext);
  if (!context) {
    throw new Error("useTheme must be used inside <ThemeProvider>");
  }
  return context;
}
