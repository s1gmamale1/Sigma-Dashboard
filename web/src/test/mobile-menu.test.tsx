import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentProps } from "react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import { MobileMenu, type MobileNavItem } from "../app/MobileMenu";
import type { AuthUser } from "../lib/types";

const items: MobileNavItem[] = [
  { to: "/", label: "Dashboard" },
  { to: "/projects", label: "Projects" },
  { to: "/reviews", label: "Reviews" },
  { to: "/team", label: "Team" },
];

const user: AuthUser = {
  id: "u-1",
  username: "leo",
  displayName: "Leo Hamato",
  role: "admin",
  isMocked: true,
};

function renderMenu(props: Partial<ComponentProps<typeof MobileMenu>> = {}) {
  const onToggleTheme = props.onToggleTheme ?? vi.fn();
  const utils = render(
    <MemoryRouter initialEntries={["/projects"]}>
      <MobileMenu
        items={items}
        user={user}
        resolvedTheme="light"
        onToggleTheme={onToggleTheme}
        {...props}
      />
    </MemoryRouter>,
  );
  return { ...utils, onToggleTheme };
}

/* The trigger is queried by label rather than by role: the component's own CSS
   hides it above the 860px breakpoint, and jsdom has no layout to tell the two
   apart. The label is the same string a screen reader announces. */
const trigger = () => screen.getByLabelText("Open navigation menu");

describe("MobileMenu", () => {
  it("is closed until the trigger is clicked, then opens a modal drawer", async () => {
    const u = userEvent.setup();
    renderMenu();

    expect(trigger()).toHaveAttribute("aria-expanded", "false");
    expect(trigger()).toHaveAttribute("aria-controls", "mobile-nav-drawer");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    await u.click(trigger());

    expect(trigger()).toHaveAttribute("aria-expanded", "true");
    const drawer = screen.getByRole("dialog");
    expect(drawer).toHaveAttribute("aria-modal", "true");
    expect(drawer).toHaveAttribute("aria-label", "Navigation menu");
    expect(drawer).toHaveAttribute("id", "mobile-nav-drawer");
  });

  it("moves focus into the drawer on open", async () => {
    const u = userEvent.setup();
    renderMenu();

    await u.click(trigger());

    const drawer = screen.getByRole("dialog");
    const close = within(drawer).getByLabelText("Close navigation menu");
    await waitFor(() => expect(close).toHaveFocus());
  });

  it("traps Tab and Shift+Tab inside the drawer", async () => {
    const u = userEvent.setup();
    renderMenu();
    await u.click(trigger());

    const drawer = screen.getByRole("dialog");
    const focusables = Array.from(
      drawer.querySelectorAll<HTMLElement>('a[href], button:not([disabled])'),
    );
    expect(focusables.length).toBeGreaterThan(2);
    const first = focusables[0];
    const last = focusables[focusables.length - 1];

    // Forward from the last focusable wraps to the first, never out to <body>.
    last.focus();
    await u.tab();
    expect(first).toHaveFocus();
    expect(drawer.contains(document.activeElement)).toBe(true);

    // Backward from the first wraps to the last.
    await u.tab({ shift: true });
    expect(last).toHaveFocus();
    expect(drawer.contains(document.activeElement)).toBe(true);

    // And a plain forward Tab in the middle stays inside too.
    first.focus();
    await u.tab();
    expect(drawer.contains(document.activeElement)).toBe(true);
  });

  it("closes on Escape and returns focus to the trigger", async () => {
    const u = userEvent.setup();
    renderMenu();
    await u.click(trigger());
    expect(screen.getByRole("dialog")).toBeInTheDocument();

    await u.keyboard("{Escape}");

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(trigger()).toHaveAttribute("aria-expanded", "false");
    await waitFor(() => expect(trigger()).toHaveFocus());
  });

  it("closes on a backdrop click", async () => {
    const u = userEvent.setup();
    renderMenu();
    await u.click(trigger());

    await u.click(screen.getByTestId("mobile-menu-backdrop"));

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    await waitFor(() => expect(trigger()).toHaveFocus());
  });

  it("closes when a nav link is clicked", async () => {
    const u = userEvent.setup();
    renderMenu();
    await u.click(trigger());

    const drawer = screen.getByRole("dialog");
    await u.click(within(drawer).getByRole("link", { name: "Reviews" }));

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("lists the primary destinations and a user section with Admin, theme and sign out", async () => {
    const u = userEvent.setup();
    const { onToggleTheme } = renderMenu();
    await u.click(trigger());

    const drawer = screen.getByRole("dialog");
    for (const item of items) {
      expect(within(drawer).getByRole("link", { name: item.label })).toHaveAttribute(
        "href",
        item.to,
      );
    }

    expect(within(drawer).getByRole("link", { name: "Admin" })).toHaveAttribute("href", "/admin");
    expect(within(drawer).getByRole("link", { name: "Sign out" })).toHaveAttribute(
      "href",
      "/login",
    );
    expect(within(drawer).getByText("Leo Hamato")).toBeInTheDocument();

    await u.click(within(drawer).getByRole("button", { name: /Switch to dark theme/ }));
    expect(onToggleTheme).toHaveBeenCalledTimes(1);
  });

  it("calls onSignOut when sign out is used and closes the drawer", async () => {
    const u = userEvent.setup();
    const onSignOut = vi.fn();
    renderMenu({ onSignOut });
    await u.click(trigger());

    await u.click(within(screen.getByRole("dialog")).getByRole("link", { name: "Sign out" }));

    expect(onSignOut).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("marks the current destination with aria-current", async () => {
    const u = userEvent.setup();
    renderMenu();
    await u.click(trigger());

    const drawer = screen.getByRole("dialog");
    expect(within(drawer).getByRole("link", { name: "Projects" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    expect(within(drawer).getByRole("link", { name: "Team" })).not.toHaveAttribute("aria-current");
  });

  it("shows an on-screen MOCKED badge only when isMocked is true", async () => {
    const u = userEvent.setup();
    const { unmount } = renderMenu({ isMocked: true });
    await u.click(trigger());

    const badge = within(screen.getByRole("dialog")).getByText("MOCKED");
    expect(badge).toBeInTheDocument();
    expect(badge).toBeVisible();

    unmount();

    renderMenu({ isMocked: false });
    await u.click(trigger());
    expect(within(screen.getByRole("dialog")).queryByText("MOCKED")).not.toBeInTheDocument();
  });

  it("never locks document scrolling while open (QA gate #5)", async () => {
    const u = userEvent.setup();
    renderMenu();

    await u.click(trigger());
    expect(document.body.style.overflow).toBe("");
    expect(document.documentElement.style.overflow).toBe("");

    await u.keyboard("{Escape}");
    expect(document.body.style.overflow).toBe("");
    expect(document.documentElement.style.overflow).toBe("");
  });
});
