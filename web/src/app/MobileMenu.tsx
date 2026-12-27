import { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { NavLink } from "react-router-dom";

import type { AuthUser, ResolvedTheme } from "../lib/types";
import "./mobile-menu.css";

export interface MobileNavItem {
  to: string;
  label: string;
}

export interface MobileMenuProps {
  items: MobileNavItem[];
  user?: AuthUser | null;
  resolvedTheme: ResolvedTheme;
  onToggleTheme: () => void;
  onSignOut?: () => void;
  isMocked?: boolean;
  /** Admin is shown only to a signed-in admin (role from GET /session). */
  showAdmin?: boolean;
}

/* Everything the drawer can hand focus to. Kept in one place because the open
   effect and the Tab trap must agree on what "first" and "last" mean. */
const FOCUSABLE = [
  "a[href]",
  "button:not([disabled])",
  "input:not([disabled])",
  "select:not([disabled])",
  "textarea:not([disabled])",
  '[tabindex]:not([tabindex="-1"])',
].join(", ");

function initialsOf(user: AuthUser): string {
  const source = user.displayName.trim() || user.username.trim();
  const parts = source.split(/\s+/).filter(Boolean);
  const letters = parts.length > 1 ? `${parts[0][0]}${parts[parts.length - 1][0]}` : source.slice(0, 2);
  return letters.toUpperCase();
}

/**
 * Narrow-viewport navigation. The trigger lives in the top bar; opening it
 * mounts a backdrop plus a right-hand drawer that behaves like a modal dialog:
 * focus moves in, Tab is trapped, Escape / backdrop / any nav link closes it,
 * and focus returns to the trigger afterwards.
 *
 * Deliberately does NOT lock `document.body` overflow — the page must still
 * scroll to the bottom at 390x844 with the menu open (W0 QA gate #5). The
 * drawer carries its own vertical scroll instead.
 */
export function MobileMenu({
  items,
  user,
  resolvedTheme,
  onToggleTheme,
  onSignOut,
  isMocked = false,
  showAdmin = false,
}: MobileMenuProps) {
  const [open, setOpen] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const drawerRef = useRef<HTMLDivElement>(null);
  /* Tells "closed because the user closed it" apart from "closed on mount", so
     the first render never steals focus. */
  const hasOpened = useRef(false);

  const close = useCallback(() => setOpen(false), []);

  useEffect(() => {
    if (open) {
      hasOpened.current = true;
      const target = closeRef.current ?? drawerRef.current?.querySelector<HTMLElement>(FOCUSABLE);
      target?.focus();
      return;
    }
    if (hasOpened.current) {
      hasOpened.current = false;
      triggerRef.current?.focus();
    }
  }, [open]);

  useEffect(() => {
    if (!open) return;

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        close();
        return;
      }
      if (event.key !== "Tab") return;

      const drawer = drawerRef.current;
      if (!drawer) return;
      const focusables = Array.from(drawer.querySelectorAll<HTMLElement>(FOCUSABLE));
      if (focusables.length === 0) return;

      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      const active = document.activeElement as HTMLElement | null;
      const inside = active !== null && drawer.contains(active);

      if (event.shiftKey ? active === first || !inside : active === last || !inside) {
        event.preventDefault();
        (event.shiftKey ? last : first).focus();
      }
    };

    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [open, close]);

  const handleSignOut = () => {
    void Promise.resolve(onSignOut?.()).finally(() => {
      close();
    });
  };

  const nextTheme: ResolvedTheme = resolvedTheme === "dark" ? "light" : "dark";

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        className="menu-button"
        aria-expanded={open}
        aria-controls="mobile-nav-drawer"
        aria-label="Open navigation menu"
        onClick={() => setOpen(true)}
      >
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true" focusable="false">
          <path
            d="M4 7h16M4 12h16M4 17h16"
            stroke="currentColor"
            strokeWidth="2"
            strokeLinecap="round"
          />
        </svg>
        Menu
      </button>

      {open ? createPortal(
        <div className="mobile-menu">
          <div
            className="mobile-menu__backdrop"
            data-testid="mobile-menu-backdrop"
            aria-hidden="true"
            onClick={close}
          />
          <div
            id="mobile-nav-drawer"
            ref={drawerRef}
            className="mobile-menu__drawer"
            role="dialog"
            aria-modal="true"
            aria-label="Navigation menu"
          >
            <div className="mobile-menu__head">
              <span className="mobile-menu__workspace">
                <strong>Sigma</strong>
                <span className="mobile-menu__support">Viper operations</span>
              </span>
              <button
                ref={closeRef}
                type="button"
                className="mobile-menu__close"
                aria-label="Close navigation menu"
                onClick={close}
              >
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true" focusable="false">
                  <path d="m6 6 12 12M18 6 6 18" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
                </svg>
                Close
              </button>
            </div>

            <nav className="mobile-menu__group" aria-label="Primary">
              <span className="mobile-menu__overline">Primary</span>
              {items.map((item) => (
                <NavLink key={item.to} to={item.to} className="mobile-menu__item" onClick={close}>
                  {item.label}
                </NavLink>
              ))}
            </nav>

            <div className="mobile-menu__group">
              <span className="mobile-menu__overline">User</span>
              {user ? (
                <p className="mobile-menu__who">
                  <span className="mobile-menu__initials" aria-hidden="true">
                    {initialsOf(user)}
                  </span>
                  <span className="mobile-menu__whotext">
                    <strong>{user.displayName || user.username}</strong>
                    <span className="mobile-menu__support">{user.role}</span>
                  </span>
                </p>
              ) : (
                <p className="mobile-menu__support mobile-menu__signedout">Not signed in</p>
              )}
              {showAdmin ? (
                <NavLink to={user?.areas ? "/administration" : "/admin"} className="mobile-menu__item" onClick={close}>
                  {user?.areas ? "Administration" : "Admin"}
                </NavLink>
              ) : null}
              <button type="button" className="mobile-menu__item" onClick={onToggleTheme}>
                Switch to {nextTheme} theme
                <span className="mobile-menu__support">Now: {resolvedTheme}</span>
              </button>
              <button type="button" className="mobile-menu__item" onClick={handleSignOut}>
                Sign out
              </button>
            </div>

            {isMocked ? <p className="mobile-menu__mocked">MOCKED</p> : null}
          </div>
        </div>,
        document.body
      ) : null}
    </>
  );
}

export default MobileMenu;
