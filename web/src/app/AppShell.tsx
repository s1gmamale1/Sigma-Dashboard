import { Fragment, useCallback, useEffect, useId, useRef, useState } from "react";
import type { ReactNode } from "react";
import { Link, NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import {
  ChevronUp,
  ChartNoAxesCombined,
  Contact,
  CircleUser,
  ClipboardCheck,
  FolderKanban,
  House,
  LogOut,
  Moon,
  Settings,
  Sun,
  Users,
} from "lucide-react";
import type { LucideIcon } from "lucide-react";

import { useTheme } from "./theme";
import { MobileMenu } from "./MobileMenu";
import { canReadArea } from "../lib/areas";
import type { AreaKey } from "../lib/types";
import { useAuth } from "../lib/auth";

export interface PrimaryNavItem {
  to: string;
  area?: AreaKey;
  label: string;
  icon: LucideIcon;
  /** Only "/" needs exact matching, or it would stay current everywhere. */
  end?: boolean;
}

/**
 * The primary destinations, and only those. Admin is deliberately absent: it
 * lives in the user menu in the sidebar footer, and is gated by the session area map.
 */
export const PRIMARY_NAV_ITEMS: PrimaryNavItem[] = [
  { to: "/", label: "Home", area: "home", icon: House, end: true },
  { to: "/team", label: "Team", area: "team", icon: Users },
  { to: "/performance", label: "Performance", area: "performance", icon: ChartNoAxesCombined },
  { to: "/people", label: "People", area: "people", icon: Contact },
  { to: "/projects", label: "Projects", area: "projects", icon: FolderKanban },
  { to: "/reviews", label: "Reviews", icon: ClipboardCheck },
];

const CRUMB_LABELS: Record<string, string> = {
  projects: "Projects",
  reviews: "Reviews",
  team: "Team",
  admin: "Admin",
  administration: "Administration",
  performance: "Performance",
  people: "People",
};

interface Crumb {
  to: string;
  label: string;
}

function safeDecodeSegment(segment: string): string {
  try {
    return decodeURIComponent(segment);
  } catch {
    return segment;
  }
}

function useBreadcrumbs(): Crumb[] {
  const { pathname } = useLocation();
  const segments = pathname.split("/").filter(Boolean);
  const crumbs: Crumb[] = [{ to: "/", label: "Sigma" }];

  if (segments.length === 0) {
    crumbs.push({ to: "/", label: "Home" });
    return crumbs;
  }

  segments.forEach((segment, index) => {
    crumbs.push({
      to: `/${segments.slice(0, index + 1).join("/")}`,
      label: CRUMB_LABELS[segment] ?? safeDecodeSegment(segment),
    });
  });
  return crumbs;
}

/** Light/Dark switch. The label names where a press goes, not where you are. */
function ThemeToggle({ className, role }: { className?: string; role?: string }) {
  const { resolvedTheme, toggleTheme } = useTheme();
  const next = resolvedTheme === "dark" ? "light" : "dark";
  const Icon = next === "dark" ? Moon : Sun;

  return (
    <button
      type="button"
      className={className}
      role={role}
      onClick={toggleTheme}
      aria-label={`Switch to ${next} theme`}
    >
      <Icon size={16} aria-hidden="true" />
      {next === "dark" ? "Dark" : "Light"}
    </button>
  );
}

/**
 * Account menu. Admin, the theme switch and Sign out live here rather than in
 * the primary rail, where its area permission is checked.
 */
function UserMenu({ onNavigate, onSignOut }: { onNavigate?: () => void; onSignOut: () => void }) {
  const { user, isMocked } = useAuth();
  const [open, setOpen] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const wrapRef = useRef<HTMLDivElement>(null);
  const triggerId = useId();
  const panelId = useId();

  const close = useCallback(
    (returnFocus: boolean) => {
      setOpen(false);
      if (returnFocus) triggerRef.current?.focus();
    },
    [setOpen],
  );

  // Opening with the keyboard has to land somewhere, so the first item takes
  // focus either way; Escape and an outside press put it back on the trigger.
  useEffect(() => {
    if (!open) return;
    panelRef.current?.querySelector<HTMLElement>("[role='menuitem']")?.focus();
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        close(true);
        return;
      }
      if (event.key === "Tab") {
        close(false);
        return;
      }
      const items = Array.from(
        panelRef.current?.querySelectorAll<HTMLElement>("[role='menuitem']") ?? [],
      );
      if (items.length === 0) return;
      const idx = items.indexOf(document.activeElement as HTMLElement);
      if (event.key === "ArrowDown") {
        event.preventDefault();
        items[(idx + 1) % items.length]?.focus();
      } else if (event.key === "ArrowUp") {
        event.preventDefault();
        items[(idx - 1 + items.length) % items.length]?.focus();
      } else if (event.key === "Home") {
        event.preventDefault();
        items[0]?.focus();
      } else if (event.key === "End") {
        event.preventDefault();
        items[items.length - 1]?.focus();
      }
    };
    const onPointerDown = (event: PointerEvent) => {
      if (!wrapRef.current?.contains(event.target as Node)) close(false);
    };
    document.addEventListener("keydown", onKeyDown);
    document.addEventListener("pointerdown", onPointerDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      document.removeEventListener("pointerdown", onPointerDown);
    };
  }, [open, close]);

  const leave = () => {
    setOpen(false);
    onNavigate?.();
  };

  return (
    <div className="usermenu" ref={wrapRef}>
      <button
        type="button"
        id={triggerId}
        ref={triggerRef}
        className="usermenu__trigger"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? panelId : undefined}
        onClick={() => setOpen((wasOpen) => !wasOpen)}
      >
        <span className="initials" aria-hidden="true">
          <CircleUser size={18} strokeWidth={1.8} />
        </span>
        <span className="usermenu__who">
          <span className="sub-title">{user ? user.displayName : "Account"}</span>
          <span className="micro">
            {user
              ? `${user.role}${user.isMocked || isMocked ? " (MOCKED)" : ""}`
              : isMocked
                ? "Not signed in — MOCKED"
                : "Not signed in"}
          </span>
        </span>
        <ChevronUp className="chevron" size={16} aria-hidden="true" />
      </button>

      {open ? (
        <div
          className="usermenu__panel"
          id={panelId}
          ref={panelRef}
          role="menu"
          aria-labelledby={triggerId}
        >
          {canReadArea(user, "administration") ? (
            <Link
              className="usermenu__item"
              role="menuitem"
              to={user?.areas ? "/administration" : "/admin"}
              onClick={leave}
            >
              <Settings size={16} strokeWidth={1.8} aria-hidden="true" />
              {user?.areas ? "Administration" : "Admin"}
            </Link>
          ) : null}
          <ThemeToggle className="usermenu__item" role="menuitem" />
          <span className="usermenu__sep" role="separator" />
          <button
            type="button"
            className="usermenu__item"
            role="menuitem"
            onClick={() => {
              leave();
              onSignOut();
            }}
          >
            <LogOut size={16} strokeWidth={1.8} aria-hidden="true" />
            Sign out
          </button>
        </div>
      ) : null}
    </div>
  );
}

function PrimaryNav({ onNavigate }: { onNavigate?: () => void }) {
  const { user } = useAuth();
  return (
    <>
      <span className="overline">Destinations</span>
      {PRIMARY_NAV_ITEMS.filter(item => !item.area || canReadArea(user, item.area)).map(({ to, label, icon: Icon, end }) => (
        <NavLink key={to} className="navitem" to={to} end={end} onClick={onNavigate}>
          <Icon size={18} strokeWidth={1.8} aria-hidden="true" />
          {label}
        </NavLink>
      ))}
    </>
  );
}

export interface AppShellProps {
  /**
   * The narrow-width navigation trigger. The MobileMenu slot passes its own;
   * without one the shell falls back to a plain Menu disclosure so Admin and
   * Sign out are still reachable below 860px, where the sidebar is hidden.
   */
  mobileMenuTrigger?: ReactNode;
}

export function AppShell({ mobileMenuTrigger }: AppShellProps) {
  const crumbs = useBreadcrumbs();
  const { pathname } = useLocation();
  const isW3Page = pathname === "/" || /^\/(performance|people|administration|admin)(\/|$)/.test(pathname);
  const navigate = useNavigate();
  const { resolvedTheme, toggleTheme } = useTheme();
  const { user, isMocked, logout } = useAuth();
  const isAdmin = canReadArea(user, "administration");
  const searchHintId = useId();

  const handleSignOut = useCallback(async () => {
    try {
      await logout();
      // AuthProvider clears cached data whenever sign-out is confirmed.
      navigate("/login", { replace: true });
    } catch {
      // The message lives in the auth provider, not here: a failed logout drops
      // to the loading gate while GET /session reconciles, which unmounts this
      // shell — a component-local error would never be seen again.
    }
  }, [logout, navigate]);

  return (
    <>
      <a className="skip-link" href="#main">
        Skip to main content
      </a>

      <div className="frame">
        <aside className="sidebar">
          <div className="workspace">
            <span className="overline">Workspace</span>
            <strong>Sigma</strong>
            <span className="support">Viper operations</span>
          </div>

          <nav className="navgroup" aria-label="Primary">
            <PrimaryNav />
          </nav>

          <div className="sidebar__foot">
            <UserMenu onSignOut={handleSignOut} />
          </div>
        </aside>

        <div>
          <header className="topbar">
            {mobileMenuTrigger ?? (
              <MobileMenu
                items={PRIMARY_NAV_ITEMS.filter(item => !item.area || canReadArea(user, item.area)).map(({ to, label }) => ({ to, label }))}
                user={user}
                resolvedTheme={resolvedTheme}
                onToggleTheme={toggleTheme}
                onSignOut={handleSignOut}
                isMocked={isMocked}
                showAdmin={isAdmin}
              />
            )}

            <nav className="topbar__crumbs" aria-label="Breadcrumb">
              {crumbs.map((crumb, index) => (
                <Fragment key={`${crumb.to}-${crumb.label}`}>
                  {index > 0 ? <span aria-hidden="true">/</span> : null}
                  {index === crumbs.length - 1 ? (
                    <span aria-current="page">{crumb.label}</span>
                  ) : (
                    <Link to={crumb.to}>{crumb.label}</Link>
                  )}
                </Fragment>
              ))}
            </nav>

            <span className="topbar__spacer" />

            <form
              className="topbar__search"
              role="search"
              onSubmit={(event) => event.preventDefault()}
            >
              <label className="sr-only" htmlFor="shell-search">
                Search records
              </label>
              <input
                className="field"
                id="shell-search"
                type="search"
                placeholder="Search records… (MOCKED)"
                aria-describedby={searchHintId}
              />
              <span className="sr-only" id={searchHintId}>
                Search is not wired yet. Typing here does nothing until the
                search API lands in a later wave.
              </span>
            </form>

            <ThemeToggle className="action action--quiet action--small" />
          </header>

          <main className="workarea" id="main">
            {/* Auth feedback is not rendered here: a failed sign-out drops to
                the loading gate while GET /session reconciles, which unmounts
                this shell, and the reconciliation may land the visitor on the
                login screen instead. One shared banner inside the auth
                provider, above both route gates, owns it. */}
            <Outlet />
          </main>
        </div>
      </div>

      {/* Label the remaining placeholder surface without calling live W3 records mocked. */}
      <div className="mock-badges" data-testid="mock-strip">
        <span className="mock-badge">MOCKED</span>
        {isW3Page && !isMocked && <span className="mock-scope">Search only</span>}
        <span className="sr-only">
          Search and legacy project and review sections are MOCKED.
          W3 records are live only when a server session is confirmed.
        </span>
      </div>
    </>
  );
}

/**
 * The empty state every route uses while it waits on an API. Shared from here
 * so the wording — and the promise that nothing is invented — cannot drift
 * between pages.
 */
export function PendingSection({
  title,
  overline,
  waits,
  id,
  as = "panel",
}: {
  title: string;
  overline?: string;
  /** Which wave fills this section, e.g. "the W2 attendance API". */
  waits: string;
  id?: string;
  as?: "panel" | "record";
}) {
  const headingId = useId();
  const head = (
    <>
      <div>
        {overline ? <span className="overline">{overline}</span> : null}
        <h2 className="section-title" id={headingId}>
          {title}
        </h2>
      </div>
      <span className="chip chip--mock">MOCKED</span>
    </>
  );
  const body = (
    <div className="empty">
      <div className="empty__body">
        <p className="sub-title">Nothing to show yet</p>
        <p className="support">
          This section stays empty until {waits} lands. No sample rows, counts or
          percentages are shown here, so nothing on screen can be mistaken for
          real data.
        </p>
      </div>
    </div>
  );

  if (as === "record") {
    return (
      <section className="record" id={id} aria-labelledby={headingId}>
        <div className="record__head">{head}</div>
        {body}
      </section>
    );
  }

  return (
    <section className="panel" id={id} aria-labelledby={headingId}>
      <div className="panel__head">{head}</div>
      <div className="panel__body panel__body--flush">{body}</div>
    </section>
  );
}
