/**
 * Named breadcrumbs.
 *
 * The trail is built from the URL, and a URL carries ids: `/projects/12/work/301`
 * read as "Home / Projects / 12 / work / 301", which names nothing a reader
 * recognises. A screen that *has* the record's name — the workspace shell knows
 * the project, the task record knows the task — publishes it here against its
 * own path, and the shell prefers it over the raw segment.
 *
 * Nothing is invented: a path with no published title keeps a neutral label
 * ("Project", "Task") while the record loads, and the registration is cleared
 * when the screen that owns it unmounts, so a stale name can never outlive the
 * record it came from.
 */
import { useEffect, useSyncExternalStore } from "react";

const titles = new Map<string, string>();
const listeners = new Set<() => void>();

/** Bumped on every change, so `useSyncExternalStore` has a stable snapshot. */
let revision = 0;

function emit(): void {
  revision += 1;
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** The published title for a path, or undefined while no screen owns it. */
export function crumbTitle(path: string): string | undefined {
  return titles.get(path);
}

/**
 * Publish `label` as the name of `path` for as long as the caller is mounted.
 *
 * Both arguments are nullable so a screen can call this unconditionally while
 * its read is still in flight — a hook that is sometimes called is not a hook.
 */
export function useCrumbTitle(path: string | null, label: string | null | undefined): void {
  useEffect(() => {
    if (path === null || typeof label !== "string" || label.trim().length === 0) return;
    titles.set(path, label.trim());
    emit();
    return () => {
      titles.delete(path);
      emit();
    };
  }, [path, label]);
}

/** Subscribes the caller to every change; the value itself is read by path. */
export function useCrumbTitlesRevision(): number {
  return useSyncExternalStore(subscribe, () => revision, () => revision);
}
