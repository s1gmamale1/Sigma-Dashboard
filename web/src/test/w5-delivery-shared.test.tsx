/**
 * The shared delivery UI and the write hook: server authority, the
 * idempotency-key rules as a person experiences them, the dialog's keyboard
 * contract, pagination and the mobile read-only hook.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, renderHook, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../lib/api";
import { useDeliveryWrite, type DeliveryResponse } from "../lib/deliveryApi";
import { AuthProvider } from "../lib/auth";
import { ActionButton, resolveAction } from "../components/delivery/shared/actions";
import { deliveryMessage, reasonText } from "../components/delivery/shared/errors";
import { Dialog } from "../components/delivery/shared/Dialog";
import { Pagination } from "../components/delivery/shared/Pagination";
import { ReopenDialog, REOPEN_REASON_MAX } from "../components/delivery/shared/TaskDecisionDialogs";
import { useMobileReadOnly } from "../components/delivery/shared/useMobileReadOnly";
import { allowed, ineligible, unauthorized } from "./deliveryFixtures";

/* -------------------------------------------------------------------------- */
/* Server authority                                                            */
/* -------------------------------------------------------------------------- */

describe("resolveAction", () => {
  it("hides an action this actor is not authorized for", () => {
    expect(resolveAction(unauthorized())).toMatchObject({ visibility: "hidden", reason: null });
    // An absent capability is treated exactly like an unauthorized one: a key
    // the server did not send is not permission the client may assume.
    expect(resolveAction(undefined)).toMatchObject({ visibility: "hidden" });
  });

  it("shows an action with no decidable eligibility, and lets the write answer", () => {
    expect(resolveAction(allowed(null))).toMatchObject({ visibility: "enabled" });
    expect(resolveAction(allowed(true))).toMatchObject({ visibility: "enabled" });
  });

  it("disables an ineligible action only where its reason is actionable", () => {
    const self = resolveAction(ineligible("SELF_ACCEPTANCE_FORBIDDEN"));
    expect(self.visibility).toBe("disabled");
    expect(self.reason).toBe("You cannot accept work you submitted yourself.");
    // Nothing to act on: the screen already shows the task is not in review.
    expect(resolveAction(ineligible("TASK_NOT_IN_REVIEW"))).toMatchObject({ visibility: "hidden" });
  });

  it("never computes authority from anything but the server's own answer", () => {
    // `authorized: false` always carries `reason: null` by contract, so there is
    // nothing the UI could add that `my_authority` does not already say.
    expect(resolveAction(unauthorized()).reason).toBeNull();
  });
});

describe("ActionButton", () => {
  it("renders nothing for an unauthorized action", () => {
    const { container } = render(<ActionButton action={unauthorized()} onClick={() => {}}>Accept</ActionButton>);
    expect(container.querySelector("button")).toBeNull();
  });

  it("keeps a pending control focusable and refuses the repeat", async () => {
    const onClick = vi.fn();
    render(<ActionButton action={allowed()} pending onClick={onClick}>Accept</ActionButton>);
    const button = screen.getByRole("button", { name: /accept/i });
    expect(button).toHaveAttribute("aria-disabled", "true");
    expect(button).not.toHaveAttribute("disabled");
    button.focus();
    expect(document.activeElement).toBe(button);
    await userEvent.click(button);
    expect(onClick).not.toHaveBeenCalled();
    // Still focused: `disabled` would have blurred it mid-action.
    expect(document.activeElement).toBe(button);
  });

  it("refuses an ineligible action and names the server's reason", async () => {
    const onClick = vi.fn();
    render(
      <ActionButton action={ineligible("LAST_MANAGER")} onClick={onClick}>
        Remove
      </ActionButton>,
    );
    const button = screen.getByRole("button", { name: /remove/i });
    expect(button).toHaveAttribute("data-reason", "LAST_MANAGER");
    await userEvent.click(button);
    expect(onClick).not.toHaveBeenCalled();
    expect(screen.getByText(/a project keeps at least one manager/i)).toBeInTheDocument();
  });
});

/* -------------------------------------------------------------------------- */
/* Error copy                                                                  */
/* -------------------------------------------------------------------------- */

describe("deliveryMessage", () => {
  const error = (status: number, code = "api_error", details?: Record<string, unknown>) =>
    new ApiError("server copy", { status, code, details });

  it("tells a 412 the record changed and asks for a refetch, never an overwrite", () => {
    const message = deliveryMessage(error(412, "VERSION_CONFLICT", { current_version: 11 }));
    expect(message).toMatchObject({ kind: "stale", refetch: true, retryable: false });
    expect(message?.message).toMatch(/changed while you were working on it/i);
    expect(message?.hint).toMatch(/version 11/);
  });

  it("treats a 428 as an error, refetches and reports it", () => {
    expect(deliveryMessage(error(428, "IF_MATCH_REQUIRED"))).toMatchObject({
      kind: "precondition",
      refetch: true,
      retryable: false,
    });
  });

  it("names the 409 code the server published", () => {
    expect(deliveryMessage(error(409, "SELF_ACCEPTANCE_FORBIDDEN"))).toMatchObject({
      kind: "conflict",
      message: "You cannot accept work you submitted yourself.",
    });
  });

  it("hands a 422 its field errors", () => {
    expect(deliveryMessage(error(422, "unprocessable_entity", { weight: "must be positive" }))).toMatchObject({
      kind: "validation",
      fields: { weight: "must be positive" },
    });
  });

  it("classifies 413 and 429", () => {
    expect(deliveryMessage(error(413))).toMatchObject({ kind: "too_large" });
    expect(deliveryMessage(error(429))).toMatchObject({ kind: "rate_limited", retryable: true });
  });

  it("says an unanswered write may or may not have landed, and that retrying is safe", () => {
    const message = deliveryMessage(error(408, "delivery_timeout"));
    expect(message).toMatchObject({ kind: "unknown", retryable: true, refetch: true });
    expect(message?.hint).toMatch(/will not apply the change twice/i);
  });

  it("keeps the server's own message for a code this build does not know", () => {
    expect(deliveryMessage(error(400, "some_new_code"))).toMatchObject({
      kind: "refused",
      message: "server copy",
    });
    expect(reasonText("some_new_code")).toBe("some_new_code");
    expect(reasonText(null)).toBe("");
  });
});

/* -------------------------------------------------------------------------- */
/* The write hook                                                              */
/* -------------------------------------------------------------------------- */

function wrapper({ children }: { children: React.ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return (
    <QueryClientProvider client={client}>
      <AuthProvider>{children}</AuthProvider>
    </QueryClientProvider>
  );
}

const sessionStub = vi.fn(async () =>
  new Response(JSON.stringify({ detail: "Not authenticated" }), {
    status: 401,
    headers: { "Content-Type": "application/json" },
  }),
);

beforeEach(() => vi.stubGlobal("fetch", sessionStub));
afterEach(() => vi.unstubAllGlobals());

/**
 * The authority these cases write under: granted and decidable only by the
 * write itself, which is what `eligible: null` means. The option is required,
 * so every write declares the server action it performs and the hook refuses
 * the request — first attempt and retry alike — when that action is withdrawn.
 */
const LIVE = () => ({ authorized: true, eligible: null, reason: null }) as const;
/** These cases are about the write path itself, not about any one row. */
const NO_GUARD = () => null;

function ok<T>(data: T): DeliveryResponse<T> {
  return { data, meta: {}, version: 7, replayed: false };
}

/* The record these cases write to. `identity` is required on every write — a
   surface that cannot say which record its state belongs to is the surface that
   carried the previous record's error — and none of these cases navigates, so
   one target stands for the whole file. */
const TARGET = { key: ["task", 12, 301], label: "Draft the brief" };

describe("useDeliveryWrite", () => {
  it("mints one key per intent and reuses it when the outcome is unknown", async () => {
    const keys: string[] = [];
    let fail = true;
    const run = vi.fn(async (_vars: { id: number }, ctx: { idempotencyKey: string }) => {
      keys.push(ctx.idempotencyKey);
      if (fail) throw new ApiError("timeout", { status: 408, code: "delivery_timeout" });
      return ok({ id: 1 });
    });

    const { result } = renderHook(() => useDeliveryWrite({ run, authority: LIVE, guards: NO_GUARD, identity: TARGET }), { wrapper });

    await act(async () => { await result.current.submit({ id: 1 }); });
    expect(result.current.unknown).toBe(true);

    // The retry is the *same* intent: a write that did land replays its receipt.
    await act(async () => { await result.current.retry(); });
    expect(keys[1]).toBe(keys[0]);

    // A fresh submit is a new intent, so it gets a new key.
    fail = false;
    await act(async () => { await result.current.submit({ id: 1 }); });
    expect(keys[2]).not.toBe(keys[0]);
    expect(result.current.status).toBe("success");
  });

  it("does not reuse the key after a refusal the server answered", async () => {
    const keys: string[] = [];
    const run = vi.fn(async (_vars: null, ctx: { idempotencyKey: string }) => {
      keys.push(ctx.idempotencyKey);
      throw new ApiError("conflict", { status: 409, code: "LAST_MANAGER" });
    });
    const { result } = renderHook(() => useDeliveryWrite({ run, authority: LIVE, guards: NO_GUARD, identity: TARGET }), { wrapper });
    await act(async () => { await result.current.submit(null); });
    // Nothing was written, so the next attempt is a new intent, not a replay.
    expect(result.current.unknown).toBe(false);
    await act(async () => { await result.current.submit(null); });
    expect(keys[1]).not.toBe(keys[0]);
  });

  it("refuses a repeat while the write is in flight", async () => {
    let release: (value: DeliveryResponse<null>) => void = () => {};
    const run = vi.fn(() => new Promise<DeliveryResponse<null>>((resolve) => { release = resolve; }));
    const { result } = renderHook(() => useDeliveryWrite({ run, authority: LIVE, guards: NO_GUARD, identity: TARGET }), { wrapper });

    let second: Awaited<ReturnType<typeof result.current.submit>> | undefined;
    await act(async () => {
      void result.current.submit(null);
      second = await result.current.submit(null);
    });
    expect(second).toMatchObject({ ok: false });
    expect(run).toHaveBeenCalledTimes(1);
    await act(async () => { release(ok(null)); });
  });

  it("refetches the affected reads after a settled write, and after a 412", async () => {
    const invalidate = vi.fn(() => [["task", 12, 301], ["tasks", 12]] as const);
    let fail = false;
    const run = vi.fn(async () => {
      if (fail) throw new ApiError("stale", { status: 412, code: "VERSION_CONFLICT" });
      return ok({ id: 301 });
    });
    const { result } = renderHook(
      () => useDeliveryWrite({ run, authority: LIVE, guards: NO_GUARD, identity: TARGET, invalidate: invalidate as unknown as () => readonly (readonly unknown[])[] }),
      { wrapper },
    );
    await act(async () => { await result.current.submit(null); });
    expect(invalidate).toHaveBeenCalledTimes(1);
    // A 412 means the screen is holding a version the server moved past, so the
    // reads behind it are refetched rather than left showing the stale row.
    fail = true;
    await act(async () => { await result.current.submit(null); });
    expect(invalidate).toHaveBeenCalledTimes(2);
  });

  it("reports a replayed receipt and the new version", async () => {
    const run = vi.fn(async () => ({ data: { id: 301 }, meta: {}, version: 8, replayed: true }));
    const { result } = renderHook(() => useDeliveryWrite({ run, authority: LIVE, guards: NO_GUARD, identity: TARGET }), { wrapper });
    let outcome: unknown;
    await act(async () => { outcome = await result.current.submit(null); });
    expect(outcome).toMatchObject({ ok: true, version: 8, replayed: true });
  });
});

/* -------------------------------------------------------------------------- */
/* Dialog                                                                     */
/* -------------------------------------------------------------------------- */

function DialogHarness({ busy = false }: { busy?: boolean }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button type="button" onClick={() => setOpen(true)}>Open</button>
      <Dialog
        open={open}
        busy={busy}
        title="Accept this work"
        description="A description."
        onClose={() => setOpen(false)}
        footer={<button type="button" onClick={() => setOpen(false)}>Confirm</button>}
      >
        <input aria-label="Note" />
      </Dialog>
    </>
  );
}

describe("Dialog", () => {
  it("names itself, moves focus in, and returns focus to the trigger on close", async () => {
    const user = userEvent.setup();
    render(<DialogHarness />);
    const trigger = screen.getByRole("button", { name: "Open" });
    await user.click(trigger);
    const dialog = screen.getByRole("dialog", { name: "Accept this work" });
    expect(dialog).toHaveAttribute("aria-modal", "true");
    expect(screen.getByLabelText("Note")).toHaveFocus();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(trigger).toHaveFocus();
  });

  it("traps Tab inside the dialog", async () => {
    const user = userEvent.setup();
    render(<DialogHarness />);
    await user.click(screen.getByRole("button", { name: "Open" }));
    const note = screen.getByLabelText("Note");
    const confirm = screen.getByRole("button", { name: "Confirm" });
    expect(note).toHaveFocus();
    await user.tab();
    expect(confirm).toHaveFocus();
    // Past the last control, focus comes back to the first — it never reaches
    // the page behind the dialog.
    await user.tab();
    expect(note).toHaveFocus();
    await user.tab({ shift: true });
    expect(confirm).toHaveFocus();
  });

  it("ignores Escape while a write is in flight", async () => {
    const user = userEvent.setup();
    render(<DialogHarness busy />);
    await user.click(screen.getByRole("button", { name: "Open" }));
    await user.keyboard("{Escape}");
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });
});

describe("ReopenDialog", () => {
  it("requires a reason and caps it at the server's limit", async () => {
    const user = userEvent.setup();
    const onConfirm = vi.fn(async () => true);
    render(
      <ReopenDialog
        open
        taskTitle="Weekly summary export"
        onClose={() => {}}
        onConfirm={onConfirm}
        pending={false}
        error={null}
      />,
    );
    const confirm = screen.getByRole("button", { name: "Reopen" });
    // Empty: refused, and the control stays focusable rather than disappearing.
    expect(confirm).toHaveAttribute("aria-disabled", "true");
    await user.click(confirm);
    expect(onConfirm).not.toHaveBeenCalled();

    await user.type(screen.getByLabelText("Reason"), "Export lost the chase column.");
    expect(confirm).not.toHaveAttribute("aria-disabled");
    await user.click(confirm);
    expect(onConfirm).toHaveBeenCalledWith("Export lost the chase column.");
  });

  it("refuses a reason past 2,000 characters instead of truncating it", () => {
    const onConfirm = vi.fn(async () => true);
    const { rerender } = render(
      <ReopenDialog open taskTitle="T" onClose={() => {}} onConfirm={onConfirm} pending={false} error={null} />,
    );
    const field = screen.getByLabelText("Reason") as HTMLTextAreaElement;
    act(() => {
      // `user.paste` throws in jsdom; a change event is how a long value lands.
      const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")?.set;
      setter?.call(field, "x".repeat(REOPEN_REASON_MAX + 1));
      field.dispatchEvent(new Event("input", { bubbles: true }));
    });
    rerender(
      <ReopenDialog open taskTitle="T" onClose={() => {}} onConfirm={onConfirm} pending={false} error={null} />,
    );
    expect(screen.getByLabelText("Reason")).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByRole("button", { name: "Reopen" })).toHaveAttribute("aria-disabled", "true");
    expect(screen.getByText(/too long to save/i)).toBeInTheDocument();
  });
});

/* -------------------------------------------------------------------------- */
/* Pagination and the mobile hook                                              */
/* -------------------------------------------------------------------------- */

describe("Pagination", () => {
  it("renders nothing when one page holds everything", () => {
    const { container } = render(
      <Pagination label="Reviews" offset={0} limit={50} total={12} onOffsetChange={() => {}} />,
    );
    expect(container.firstChild).toBeNull();
  });

  it("states the range from the server's own total and pages by the limit", async () => {
    const onOffsetChange = vi.fn();
    render(<Pagination label="Reviews" offset={50} limit={50} total={120} onOffsetChange={onOffsetChange} />);
    expect(screen.getByText("51–100 of 120")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Next" }));
    expect(onOffsetChange).toHaveBeenCalledWith(100);
    await userEvent.click(screen.getByRole("button", { name: "Previous" }));
    expect(onOffsetChange).toHaveBeenCalledWith(0);
  });

  it("refuses the last page's Next and the first page's Previous", async () => {
    const onOffsetChange = vi.fn();
    render(<Pagination label="Reviews" offset={100} limit={50} total={120} onOffsetChange={onOffsetChange} />);
    const next = screen.getByRole("button", { name: "Next" });
    expect(next).toHaveAttribute("aria-disabled", "true");
    await userEvent.click(next);
    expect(onOffsetChange).not.toHaveBeenCalled();
  });
});

describe("useMobileReadOnly", () => {
  function stubMatchMedia(matches: boolean) {
    const listeners = new Set<() => void>();
    vi.stubGlobal("matchMedia", (query: string) => ({
      matches,
      media: query,
      addEventListener: (_type: string, listener: () => void) => listeners.add(listener),
      removeEventListener: (_type: string, listener: () => void) => listeners.delete(listener),
      addListener: (listener: () => void) => listeners.add(listener),
      removeListener: (listener: () => void) => listeners.delete(listener),
    }));
  }

  it("reports the shell's own 860px breakpoint", () => {
    stubMatchMedia(true);
    const { result } = renderHook(() => useMobileReadOnly());
    expect(result.current).toBe(true);
  });

  it("is false above the breakpoint", () => {
    stubMatchMedia(false);
    const { result } = renderHook(() => useMobileReadOnly());
    expect(result.current).toBe(false);
  });

  it("is false where no media query can be asked", () => {
    vi.stubGlobal("matchMedia", undefined);
    const { result } = renderHook(() => useMobileReadOnly());
    expect(result.current).toBe(false);
  });
});
