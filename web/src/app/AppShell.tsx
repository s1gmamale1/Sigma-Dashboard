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
import { crumbTitle, useCrumbTitlesRevision } from "./crumbTitles";
import { BubbleField } from "./BubbleField";
import { MobileMenu } from "./MobileMenu";
import { OutlivedWriteNotices } from "./OutlivedWrites";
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
  // GET /api/v1/platform/reviews is gated on the projects area
  // (`delivery/reviews.py`, `require_area("projects")`) and so is the route, so
  // the nav item is too — an ungated link only leads to the generic not-found.
  { to: "/reviews", label: "Reviews", area: "projects", icon: ClipboardCheck },
];

/**
 * The four destinations the phone tab bar carries, in order; everything else
 * the session may reach stays in the drawer behind Menu. Chosen for the work
 * that is actually done on a phone — Home, Team Tonight and the two delivery
 * queues — and for labels that fit a fifth of 390px without truncating, which
 * "Performance" did not.
 */
export const TAB_BAR_PATHS = ["/", "/team", "/projects", "/reviews"] as const;

const CRUMB_LABELS: Record<string, string> = {
  projects: "Projects",
  reviews: "Reviews",
  team: "Team",
  admin: "Admin",
  administration: "Administration",
  performance: "Performance",
  people: "People",
  work: "Work",
  milestones: "Milestones",
  activity: "Activity",
};

/**
 * What a record segment is called before its own screen has published a name.
 *
 * An id is not a label, so the collection it sits under says what kind of
 * record it is. It is neutral on purpose: the real title replaces it the moment
 * the read lands, and until then the trail must not claim a name it lacks.
 */
const RECORD_LABELS: Record<string, string> = {
  projects: "Project",
  work: "Task",
  people: "Person",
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

/**
 * The trail, or nothing. On a top-level page ("/", "/team", "/projects") it
 * said "Sigma / Team" above an h1 that already says Team, which is a line of
 * chrome that leads nowhere — so those pages get none. It appears the moment
 * there is somewhere above the current page to go back to.
 */
function useBreadcrumbs(): Crumb[] {
  const { pathname } = useLocation();
  // Subscribes the shell to every published title; the values are read by path.
  useCrumbTitlesRevision();
  const segments = pathname.split("/").filter(Boolean);
  if (segments.length < 2) return [];
  const crumbs: Crumb[] = [{ to: "/", label: "Home" }];

  segments.forEach((segment, index) => {
    const to = `/${segments.slice(0, index + 1).join("/")}`;
    const published = crumbTitle(to);
    const neutral = /^\d+$/.test(segment) ? RECORD_LABELS[segments[index - 1] ?? ""] : undefined;
    crumbs.push({
      to,
      label: published ?? CRUMB_LABELS[segment] ?? neutral ?? safeDecodeSegment(segment),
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
      {PRIMARY_NAV_ITEMS.filter(item => !item.area || canReadArea(user, item.area)).map(({ to, label, icon: Icon, end }) => (
        <NavLink key={to} className="segmented__item" to={to} end={end} onClick={onNavigate}>
          <Icon size={17} strokeWidth={1.9} aria-hidden="true" />
          <span className="segmented__label">{label}</span>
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
  const navigate = useNavigate();
  const { resolvedTheme, toggleTheme } = useTheme();
  const { user, isMocked, logout } = useAuth();
  const isAdmin = canReadArea(user, "administration");
  const navItems = PRIMARY_NAV_ITEMS
    .filter(item => !item.area || canReadArea(user, item.area))
    .map(({ to, label, icon, end }) => ({ to, label, icon, end }));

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

      {/* Ambient glass bubbles: gutters and empty bands only, behind every
          surface, decorative, and absent entirely where WebGL is. */}
      <BubbleField />

      <div className="frame app-shell">
        {/* The floating glass pill. Glass Console puts the brand, the whole
            primary nav and the account in one piece of chrome; there is no
            sidebar, and data never sits on glass. */}
        <header className="topbar glass--liquid">
          <Link className="brand" to="/">
            <span className="sigma-orb" aria-hidden="true" />
            <span className="brand__name">Sigma</span>
          </Link>

          <nav className="segmented" aria-label="Primary">
            <PrimaryNav />
          </nav>

          <span className="topbar__spacer" />

          <ThemeToggle className="iconbtn" />
          <UserMenu onSignOut={handleSignOut} />
        </header>

        <main className="workarea" id="main">
          {crumbs.length ? (
            <nav className="crumbs" aria-label="Breadcrumb">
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
          ) : null}

          {/* A write whose screen the person has already left. Nothing aborts a
              write, so its refusal can land after the record it was for is
              gone: the write hook may not publish that onto the record which
              replaced it, and dropping it would be a failure in silence. It is
              reported here instead — once, above whichever screen is current,
              naming the record, with no retry to press. */}
          <OutlivedWriteNotices />

          {/* Auth feedback is not rendered here: a failed sign-out drops to
              the loading gate while GET /session reconciles, which unmounts
              this shell, and the reconciliation may land the visitor on the
              login screen instead. One shared banner inside the auth
              provider, above both route gates, owns it. */}
          <Outlet />
        </main>

        {/* Narrow widths: the floating liquid-glass tab bar replaces the
            topbar's segmented nav. It carries the same destinations, and its
            last tab opens the drawer that holds Admin, the theme switch and
            Sign out. */}
        {mobileMenuTrigger ?? (
          <MobileMenu
            items={navItems}
            tabs={navItems.filter(item => (TAB_BAR_PATHS as readonly string[]).includes(item.to))}
            user={user}
            resolvedTheme={resolvedTheme}
            onToggleTheme={toggleTheme}
            onSignOut={handleSignOut}
            isMocked={isMocked}
            showAdmin={isAdmin}
          />
        )}
      </div>

      {/* No global MOCKED strip. It was a standing claim about the whole app,
          made when projects and reviews were placeholders; they are real reads
          now, so on signed-in records it would have been a false label. What is
          still waiting on an API says so where it is (the Team sections' own
          chip), and a MOCKED *preview* viewer is named in the account menu and
          on each page head, which is the one place it is true. */}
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
