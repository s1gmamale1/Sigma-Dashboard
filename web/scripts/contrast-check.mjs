#!/usr/bin/env node
/* global window, document */
/* ============================================================================
   Rendered contrast + overflow check (Direction B "Paper Desk").

   Drives the built SPA in real Chrome through playwright-core, injects
   axe-core and runs the WCAG AA `color-contrast` rule against every
   route x viewport x theme. It also asserts the three things the W0 QA gate
   cares about beyond colour:

     - zero horizontal overflow (scrollWidth <= clientWidth),
     - at 390x844 the page scrolls to the bottom cleanly, with the mobile menu
       both closed and open,
     - zero console.error and zero uncaught page errors (the SPA's expected
       session probe against a stopped platform API is filtered out; real JS
       and React errors are not).

   Usage:
     node scripts/contrast-check.mjs [--url <baseUrl>] [--out <dir>]

   With no --url it spawns `npx vite preview --host 127.0.0.1 --port 4175`
   from web/, waits until it answers, and kills it on exit. That needs a build:
   run `npm run build` first.

   Exit code: 0 when everything is clean, 1 when anything failed.
   ========================================================================== */

import { spawn } from "node:child_process";
import { access, mkdir, writeFile } from "node:fs/promises";
import { get } from "node:http";
import path from "node:path";
import process from "node:process";
import { fileURLToPath } from "node:url";

import { installMockApi } from "./w3-visual-fixtures.mjs";
import axe from "axe-core";
import { chromium } from "playwright-core";

const WEB_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const CHROME_PATH = "/usr/bin/google-chrome";
const PREVIEW_PORT = Number(process.env.SIGMA_VISUAL_PORT ?? 4175);
const PREVIEW_URL = `http://127.0.0.1:${PREVIEW_PORT}`;
const THEME_STORAGE_KEY = "sigma-ui-theme";
/* Receipts land inside the checkout by default (gitignored), so the script is
   runnable on any machine. A QA box that files them elsewhere passes `--out`
   or sets SIGMA_VISUAL_OUT rather than having its own path baked in here. */
const DEFAULT_OUT = process.env.SIGMA_VISUAL_OUT || path.join(WEB_ROOT, "qa-out");

/* Each Team section is its own case: the four tabs are deep-linkable through
   ?tab=, they render different column strips, and only one panel is mounted at
   a time — so a single /team case would leave three sections unchecked.
   ?tab=tonight is the default section, which is why plain /team is not repeated. */
const ROUTES = [
  { name: "home", path: "/" },
  /* The W5 delivery screens are `mockOnly`: their record ids are the synthetic
     fixture's, so against a live backend they would be the generic not-found
     rather than the screen under test. The id in the path has to be numeric —
     `parseRecordId` answers NotFound for anything else, which is why the old
     `/projects/demo` case is gone. `expectHeading` / `expectRegion` is what
     keeps each case honest if a route regresses into an empty state: the shell
     renders either way, so `.frame` alone proves nothing about the screen. */
  { name: "portfolio", path: "/projects", mockOnly: true, expectHeading: "Projects" },
  { name: "project-overview", path: "/projects/12", mockOnly: true, expectHeading: "Academy Platform" },
  { name: "project-board", path: "/projects/12/work", mockOnly: true, expectRegion: "Todo" },
  {
    /* The board with its create dialog open: a modal over real content is the
       one state the static cases never reach, and where a focus trap, a glass
       surface and a contrast failure all actually show up. */
    name: "project-board-dialog",
    path: "/projects/12/work",
    mockOnly: true,
    expectRegion: "Todo",
    openDialog: "Add a task",
  },
  /* Every tab under the workspace shares its `<h1>` (the project's name), so a
     tab is proved by a record only that tab renders. */
  { name: "project-task", path: "/projects/12/work/301", mockOnly: true, expectText: "Daily attendance marks" },
  { name: "project-milestones", path: "/projects/12/milestones", mockOnly: true, expectText: "Attendance rebuild" },
  { name: "project-activity", path: "/projects/12/activity", mockOnly: true, expectText: "Baseline 2 after the November re-plan." },
  { name: "reviews", path: "/reviews", mockOnly: true, expectHeading: "Reviews" },
  { name: "team-tonight", path: "/team?tab=tonight" },
  { name: "team-history", path: "/team?tab=history" },
  { name: "team-reports", path: "/team?tab=reports" },
  { name: "team-performance", path: "/team?tab=performance" },
  { name: "performance", path: "/performance" },
  { name: "performance-detail", path: "/performance/71" },
  { name: "people", path: "/people" },
  { name: "person-profile", path: "/people/71" },
  { name: "administration", path: "/administration" },
  { name: "admin", path: "/admin" },
  { name: "login", path: "/login" },
  /* The temp-password screen. Only a session that actually owes the server a
     new password renders it — its gate sends everybody else away — so the
     fixture flips `must_change_password` and the case runs under --mock-api
     only. It is deliberately *not* the app shell: `expectShell: false` and the
     heading check below are what keep this case honest if the gate regresses. */
  { name: "change-password", path: "/change-password", mockOnly: true, mustChangePassword: true, expectShell: false },
];

/** Routes this run can actually reach: `mockOnly` cases need the fixtures. */
const routesFor = (mockApi) => ROUTES.filter((route) => !route.mockOnly || mockApi);

/* The two desktop widths the lane checks (1440x900 and 1280x800) plus the
   phone. 1280 is the one that catches a column strip or a two-column record
   rail that only just fits at 1440. */
const MOBILE_VIEWPORT = { width: 390, height: 844 };
const VIEWPORTS = [
  { width: 1440, height: 900 },
  { width: 1280, height: 800 },
  MOBILE_VIEWPORT,
];

const THEMES = ["light", "dark"];

/* The SPA probes the session endpoint on boot. With no platform API running
   that is an expected 404 / connection refusal, not a UI defect. Everything
   else -- including React warnings and thrown errors -- still counts. */
const EXPECTED_NOISE = [
  /\/api\/v1\/platform\/auth\/session/,
  /net::ERR_CONNECTION_REFUSED.*\/api\//,
  /ECONNREFUSED/,
];

function isExpectedNoise(text, url = "") {
  if (url && /\/api\/v1\/platform\/auth\/session/.test(url)) return true;
  return EXPECTED_NOISE.some((pattern) => pattern.test(text));
}

function parseArgs(argv) {
  const args = { url: null, out: DEFAULT_OUT, mockApi: false };
  for (let i = 0; i < argv.length; i += 1) {
    const flag = argv[i];
    if (flag === "--mock-api") {
      args.mockApi = true;
    } else if (flag === "--url") {
      args.url = argv[i + 1];
      i += 1;
    } else if (flag === "--out") {
      args.out = argv[i + 1];
      i += 1;
    } else if (flag === "--help" || flag === "-h") {
      args.help = true;
    } else {
      throw new Error(`Unknown argument: ${flag}`);
    }
  }
  if (args.url === undefined || args.out === undefined) {
    throw new Error("--url and --out each need a value");
  }
  return args;
}

function probe(url) {
  return new Promise((resolve) => {
    const request = get(url, (response) => {
      response.resume();
      resolve(typeof response.statusCode === "number" && response.statusCode < 500);
    });
    request.on("error", () => resolve(false));
    request.setTimeout(2000, () => {
      request.destroy();
      resolve(false);
    });
  });
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function waitForServer(url, timeoutMs = 60000, hasExited = () => false) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (hasExited()) return false;
    if (await probe(url)) return true;
    await sleep(500);
  }
  return false;
}

async function startPreview() {
  try {
    await access(path.join(WEB_ROOT, "dist", "index.html"));
  } catch {
    throw new Error(
      "web/dist/index.html is missing. Run `npm run build` first, or pass --url for an already running server.",
    );
  }

  if (await probe(PREVIEW_URL)) throw new Error(`Preview port ${PREVIEW_PORT} is already in use; set SIGMA_VISUAL_PORT to a free port.`);
  const child = spawn(
    process.execPath,
    [path.join(WEB_ROOT, "node_modules/vite/bin/vite.js"), "preview", "--host", "127.0.0.1", "--port", String(PREVIEW_PORT), "--strictPort"],
    { cwd: WEB_ROOT, stdio: ["ignore", "pipe", "pipe"] },
  );
  let log = "";
  child.stdout.on("data", (chunk) => {
    log += String(chunk);
  });
  child.stderr.on("data", (chunk) => {
    log += String(chunk);
  });

  const stop = () => {
    if (!child.killed) child.kill("SIGTERM");
  };
  process.on("exit", stop);
  process.on("SIGINT", () => {
    stop();
    process.exit(130);
  });
  process.on("SIGTERM", () => {
    stop();
    process.exit(143);
  });

  const ready = await waitForServer(PREVIEW_URL, 15000, () => child.exitCode !== null);
  if (!ready) {
    stop();
    throw new Error(`vite preview did not come up on ${PREVIEW_URL}.\n${log}`);
  }
  return { baseUrl: PREVIEW_URL, stop };
}

const AXE_OPTIONS = {
  runOnly: { type: "rule", values: ["color-contrast"] },
  resultTypes: ["violations"],
};

async function runAxe(page) {
  await page.addScriptTag({ content: axe.source });
  const violations = await page.evaluate(async (options) => {
    const results = await window.axe.run(document, options);
    return results.violations.map((violation) => ({
      id: violation.id,
      impact: violation.impact,
      help: violation.help,
      helpUrl: violation.helpUrl,
      nodes: violation.nodes.map((node) => ({
        target: node.target,
        html: node.html.slice(0, 240),
        summary: node.failureSummary,
        contrastRatio: node.any?.[0]?.data?.contrastRatio ?? null,
        fgColor: node.any?.[0]?.data?.fgColor ?? null,
        bgColor: node.any?.[0]?.data?.bgColor ?? null,
        expected: node.any?.[0]?.data?.expectedContrastRatio ?? null,
      })),
    }));
  }, AXE_OPTIONS);
  return violations;
}

function metrics(page) {
  return page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    clientWidth: document.documentElement.clientWidth,
    scrollHeight: document.documentElement.scrollHeight,
    clientHeight: document.documentElement.clientHeight,
  }));
}

async function scrollToBottom(page) {
  try {
    const result = await page.evaluate(() => {
      window.scrollTo(0, document.documentElement.scrollHeight);
      return {
        scrollY: window.scrollY,
        scrollHeight: document.documentElement.scrollHeight,
        clientHeight: document.documentElement.clientHeight,
      };
    });
    const reachedBottom = result.scrollY + result.clientHeight >= result.scrollHeight - 2;
    const clean = result.scrollHeight >= result.clientHeight && reachedBottom;
    return {
      ok: clean,
      ...result,
      error: clean
        ? null
        : `scroll failed (scrollY=${result.scrollY}, clientHeight=${result.clientHeight}, scrollHeight=${result.scrollHeight})`,
    };
  } catch (error) {
    return { ok: false, error: String(error && error.message ? error.message : error) };
  }
}

/* Route guard: app routes need a session. Credentials come from the
   environment (a synthetic seeded user on the local backend), never from the
   repo. The /login cases stay signed out, because a signed-in /login redirects. */
const LOGIN_USER = process.env.SIGMA_E2E_USER ?? "";
const LOGIN_PASSWORD = process.env.SIGMA_E2E_PASSWORD ?? "";

/* One real login for the whole run. The backend rate-limits login (5 per
   60 s), so signing in per case would trip 429. The session cookies are
   captured once and replayed into every guarded case's browser context. */
let sharedSessionCookies = null;

async function signIn(context, baseUrl) {
  if (!sharedSessionCookies) {
    const response = await context.request.post(new URL("/api/v1/platform/auth/login", baseUrl).toString(), {
      data: { username: LOGIN_USER, password: LOGIN_PASSWORD },
    });
    if (!response.ok()) {
      throw new Error(`login for contrast run failed with HTTP ${response.status()}`);
    }
    const state = await context.request.storageState();
    sharedSessionCookies = state.cookies;
    await context.clearCookies();
  }
  await context.addCookies(sharedSessionCookies);
}

async function checkCase({ browser, baseUrl, outDir, route, viewport, theme, menuOpen = false, mockApi = false }) {
  const label = `${route.name}-${viewport.width}x${viewport.height}-${theme}${menuOpen ? "-menu-open" : ""}`;
  const record = {
    name: label,
    route: route.path,
    viewport: `${viewport.width}x${viewport.height}`,
    theme,
    menuOpen,
    themeOk: false,
    contrastViolations: [],
    horizontalOverflow: null,
    scroll: null,
    consoleErrors: [],
    pageErrors: [],
    ignoredConsole: [],
    screenshot: null,
    failures: [],
  };

  const context = await browser.newContext({
    viewport: { width: viewport.width, height: viewport.height },
    deviceScaleFactor: 1,
    reducedMotion: "reduce",
  });
  /* Runs before any page script on every navigation, so the app reads the
     theme on first paint rather than flipping after hydration. */
  await context.addInitScript(
    ([key, value]) => {
      try {
        window.localStorage.setItem(key, value);
      } catch {
        /* about:blank has no accessible storage; the real origin does. */
      }
    },
    [THEME_STORAGE_KEY, theme],
  );

  const wantsSession = route.path !== "/login";
  record.signedIn = false;
  if (mockApi) {
    await installMockApi(context, wantsSession, { mustChangePassword: route.mustChangePassword === true });
    record.signedIn = wantsSession;
    record.dataMode = "MOCKED synthetic API fixtures";
  } else if (wantsSession) {
    if (!LOGIN_USER || !LOGIN_PASSWORD) {
      record.failures.push("SIGMA_E2E_USER / SIGMA_E2E_PASSWORD not set; guarded routes need a signed-in session");
    } else {
      try {
        await signIn(context, baseUrl);
        record.signedIn = true;
      } catch (error) {
        record.failures.push(String(error && error.message ? error.message : error));
      }
    }
  }

  const page = await context.newPage();
  page.on("console", (message) => {
    if (message.type() !== "error") return;
    const text = message.text();
    const locUrl = message.location()?.url ?? "";
    if (isExpectedNoise(text, locUrl)) {
      record.ignoredConsole.push(text.slice(0, 240));
      return;
    }
    record.consoleErrors.push(text.slice(0, 500));
  });
  page.on("pageerror", (error) => {
    const text = `${error.name}: ${error.message}`;
    if (isExpectedNoise(text)) {
      record.ignoredConsole.push(text.slice(0, 240));
      return;
    }
    record.pageErrors.push(text.slice(0, 500));
  });

  try {
    const target = new URL(route.path, baseUrl);
    const response = await page.goto(target.toString(), { waitUntil: "domcontentloaded", timeout: 30000 });
    record.status = response ? response.status() : null;
    await page.waitForLoadState("load");
    await page.waitForTimeout(400);
    if (route.path === "/administration") {
      await page.getByRole("heading", { level: 1, name: "Administration" }).waitFor();
      if (mockApi) {
        await page.getByRole("button", { name: "Synthetic User" }).click();
        await page.getByText("Password change required").waitFor();
      }
    }
    /* Compared with the query string, not just the pathname: a Team case is
       only on the section it asked for if ?tab= survived the navigation. */
    const landed = new URL(page.url());
    record.finalPath = `${landed.pathname}${landed.search}`;
    const expectedPath = `${target.pathname}${target.search}`;
    if (record.finalPath !== expectedPath) {
      record.failures.push(`landed on ${record.finalPath}, expected ${expectedPath}`);
    }
    if (route.mustChangePassword) {
      /* The one thing this visitor can act on, and nothing else: the shell may
         not mount while the obligation stands. */
      await page.getByRole("heading", { level: 1, name: "Set a new password" }).waitFor();
      record.changePasswordScreen = true;
      if ((await page.locator(".frame").count()) > 0) {
        record.failures.push("app shell (.frame) rendered instead of the change-password screen");
      }
      for (const field of ["Current password", "New password", "Confirm new password"]) {
        if ((await page.getByLabel(field, { exact: true }).count()) === 0) {
          record.failures.push(`change-password screen is missing the "${field}" field`);
        }
      }
    } else if (wantsSession && route.expectShell !== false) {
      const shell = await page.locator(".frame").count();
      if (shell === 0) record.failures.push("signed-in app shell (.frame) not rendered");
    }

    /* The screen itself, not just the shell around it. A delivery route whose
       reads were concealed, 404'd or left loading still renders `.frame`, so
       without this a whole screen could go missing and every case still pass. */
    if (route.expectHeading) {
      try {
        await page.getByRole("heading", { level: 1, name: route.expectHeading }).first().waitFor({ timeout: 10000 });
      } catch {
        record.failures.push(`no level-1 heading "${route.expectHeading}" on this screen`);
      }
    }
    if (route.expectRegion) {
      try {
        await page.getByRole("region", { name: route.expectRegion }).first().waitFor({ timeout: 10000 });
      } catch {
        record.failures.push(`no region "${route.expectRegion}" on this screen`);
      }
    }
    if (route.expectText) {
      try {
        await page.getByText(route.expectText, { exact: false }).first().waitFor({ timeout: 10000 });
      } catch {
        record.failures.push(`the record "${route.expectText}" did not render on this screen`);
      }
    }

    /* A modal over real content, checked where it actually lives: the trigger is
       a write control, so it is absent at 390 by design (projects are read-only
       on a phone) and the case records that rather than failing. */
    if (route.openDialog) {
      const trigger = page.getByRole("button", { name: route.openDialog }).first();
      if ((await trigger.count()) === 0) {
        record.dialogSkipped = `no "${route.openDialog}" control at this viewport`;
        if (viewport.width > 860) {
          record.failures.push(`no "${route.openDialog}" control to open the dialog with`);
        }
      } else {
        await trigger.click();
        const dialog = page.locator('[role="dialog"]').first();
        try {
          await dialog.waitFor({ state: "visible", timeout: 5000 });
        } catch {
          record.failures.push(`"${route.openDialog}" did not open a [role=dialog]`);
        }
        record.dialogVisible = await dialog.isVisible().catch(() => false);
        record.dialogModal = (await dialog.getAttribute("aria-modal").catch(() => null)) === "true";
        if (record.dialogVisible && !record.dialogModal) {
          record.failures.push("[role=dialog] is not aria-modal=true");
        }
        /* Keyboard-only operation: the trap has to have moved focus inside the
           dialog, or Tab walks the page behind it. */
        const focusInside = await page.evaluate(() => {
          const dialogEl = document.querySelector('[role="dialog"]');
          return dialogEl !== null && dialogEl.contains(document.activeElement);
        });
        record.dialogFocusTrapped = focusInside;
        if (record.dialogVisible && !focusInside) {
          record.failures.push("focus is outside the open dialog");
        }
        await page.waitForTimeout(250);
      }
    }

    const appliedTheme = await page.evaluate(() =>
      document.documentElement.getAttribute("data-theme"),
    );
    record.appliedTheme = appliedTheme;
    record.themeOk = appliedTheme === theme;
    if (!record.themeOk) {
      record.failures.push(`documentElement data-theme is "${appliedTheme}", expected "${theme}"`);
    }

    if (menuOpen) {
      const triggerCount = await page.locator(".menu-button").count();
      if (triggerCount === 0) {
        record.failures.push("no .menu-button in the top bar at this viewport");
      } else {
        await page.locator(".menu-button").first().click();
        const dialog = page.locator('[role="dialog"]').first();
        await dialog.waitFor({ state: "visible", timeout: 5000 });
        record.dialogVisible = await dialog.isVisible();
        record.dialogModal = (await dialog.getAttribute("aria-modal")) === "true";
        if (!record.dialogVisible) record.failures.push("[role=dialog] did not become visible");
        if (!record.dialogModal) record.failures.push("[role=dialog] is not aria-modal=true");
        await page.waitForTimeout(250);
      }
    }

    record.contrastViolations = await runAxe(page);
    if (record.contrastViolations.length > 0) {
      const nodes = record.contrastViolations.reduce((sum, v) => sum + v.nodes.length, 0);
      record.failures.push(`${nodes} color-contrast violation node(s)`);
    }

    const box = await metrics(page);
    record.horizontalOverflow = {
      scrollWidth: box.scrollWidth,
      clientWidth: box.clientWidth,
      ok: box.scrollWidth <= box.clientWidth,
    };
    if (!record.horizontalOverflow.ok) {
      record.failures.push(
        `horizontal overflow: scrollWidth ${box.scrollWidth} > clientWidth ${box.clientWidth}`,
      );
    }

    const shotName = `b-${label}.png`;
    const shotPath = path.join(outDir, "screenshots", shotName);
    await page.screenshot({ path: shotPath });
    record.screenshot = shotPath;

    if (viewport.height === 844 && viewport.width === 390) {
      record.scroll = await scrollToBottom(page);
      if (!record.scroll.ok) {
        record.failures.push(`scroll to bottom failed: ${record.scroll.error}`);
      }
      const afterScroll = await metrics(page);
      if (afterScroll.scrollWidth > afterScroll.clientWidth) {
        record.failures.push(
          `horizontal overflow after scrolling: ${afterScroll.scrollWidth} > ${afterScroll.clientWidth}`,
        );
      }
    }
  } catch (error) {
    record.failures.push(`check threw: ${String(error && error.message ? error.message : error)}`);
  } finally {
    await context.close();
  }

  if (record.consoleErrors.length > 0) {
    record.failures.push(`${record.consoleErrors.length} console.error`);
  }
  if (record.pageErrors.length > 0) {
    record.failures.push(`${record.pageErrors.length} uncaught page error(s)`);
  }
  record.ok = record.failures.length === 0;
  return record;
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  if (args.help) {
    process.stdout.write(
      "Usage: node scripts/contrast-check.mjs [--url <baseUrl>] [--out <dir>] [--mock-api]\n",
    );
    return 0;
  }

  const outDir = path.resolve(args.out);
  await mkdir(path.join(outDir, "screenshots"), { recursive: true });

  let baseUrl = args.url;
  let stopPreview = null;
  if (!baseUrl) {
    const preview = await startPreview();
    baseUrl = preview.baseUrl;
    stopPreview = preview.stop;
  } else if (!(await waitForServer(baseUrl, 15000))) {
    throw new Error(`No server answering at ${baseUrl}`);
  }

  const browser = await chromium.launch({
    executablePath: CHROME_PATH,
    args: [
      "--no-sandbox",
      "--disable-dev-shm-usage",
      "--force-prefers-reduced-motion",
      "--hide-scrollbars",
    ],
  });

  const cases = [];
  try {
    for (const viewport of VIEWPORTS) {
      for (const theme of THEMES) {
        for (const route of routesFor(args.mockApi)) {
          const record = await checkCase({ browser, baseUrl, outDir, route, viewport, theme, mockApi: args.mockApi });
          cases.push(record);
          process.stdout.write(`${record.ok ? "PASS" : "FAIL"}  ${record.name}\n`);
          for (const failure of record.failures) process.stdout.write(`        - ${failure}\n`);
        }
      }
    }

    /* The QA gate case: home at 390x844 with the drawer open, in both themes. */
    for (const theme of THEMES) {
      const record = await checkCase({
        browser,
        baseUrl,
        outDir,
        route: ROUTES[0],
        viewport: MOBILE_VIEWPORT,
        theme,
        menuOpen: true,
        mockApi: args.mockApi,
      });
      cases.push(record);
      process.stdout.write(`${record.ok ? "PASS" : "FAIL"}  ${record.name}\n`);
      for (const failure of record.failures) process.stdout.write(`        - ${failure}\n`);
    }

    /* W2 gate: each Team section at 390x844 with the drawer open, both themes. */
    for (const theme of THEMES) {
      for (const route of ROUTES.filter((r) => r.name.startsWith("team-"))) {
        const record = await checkCase({
          browser,
          baseUrl,
          outDir,
          route,
          viewport: MOBILE_VIEWPORT,
          theme,
          menuOpen: true,
          mockApi: args.mockApi,
        });
        cases.push(record);
        process.stdout.write(`${record.ok ? "PASS" : "FAIL"}  ${record.name}\n`);
        for (const failure of record.failures) process.stdout.write(`        - ${failure}\n`);
      }
    }
  } finally {
    await browser.close();
    if (stopPreview) stopPreview();
  }

  const summary = {
    cases: cases.length,
    passed: cases.filter((c) => c.ok).length,
    failed: cases.filter((c) => !c.ok).length,
    contrastViolationNodes: cases.reduce(
      (sum, c) => sum + c.contrastViolations.reduce((n, v) => n + v.nodes.length, 0),
      0,
    ),
    horizontalOverflowFailures: cases.filter((c) => c.horizontalOverflow && !c.horizontalOverflow.ok)
      .length,
    scrollFailures: cases.filter((c) => c.scroll && !c.scroll.ok).length,
    consoleErrors: cases.reduce((sum, c) => sum + c.consoleErrors.length, 0),
    pageErrors: cases.reduce((sum, c) => sum + c.pageErrors.length, 0),
    themeMismatches: cases.filter((c) => !c.themeOk).length,
  };

  const report = {
    generatedAt: new Date().toISOString(),
    baseUrl,
    direction: "B (Paper Desk)",
    dataMode: args.mockApi ? "MOCKED synthetic API fixtures; no backend verification" : "Live API",
    axeVersion: axe.version,
    rule: "color-contrast (WCAG 2 AA)",
    chromeExecutable: CHROME_PATH,
    routes: routesFor(args.mockApi),
    viewports: VIEWPORTS.map((v) => `${v.width}x${v.height}`),
    themes: THEMES,
    summary,
    cases,
  };

  const reportPath = path.join(outDir, "contrast-report.json");
  await writeFile(reportPath, `${JSON.stringify(report, null, 2)}\n`, "utf8");

  process.stdout.write(
    `\n${summary.passed}/${summary.cases} cases clean. Report: ${reportPath}\n` +
      `contrast nodes: ${summary.contrastViolationNodes}, overflow: ${summary.horizontalOverflowFailures}, ` +
      `scroll: ${summary.scrollFailures}, console.error: ${summary.consoleErrors}, ` +
      `pageerror: ${summary.pageErrors}, theme mismatch: ${summary.themeMismatches}\n`,
  );

  return summary.failed === 0 ? 0 : 1;
}

main()
  .then((code) => {
    process.exit(code);
  })
  .catch((error) => {
    process.stderr.write(`contrast-check failed: ${error && error.stack ? error.stack : error}\n`);
    process.exit(1);
  });
