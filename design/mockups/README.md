# Sigma Dashboard — W0 design mockups

**Label: Mocked.** Static HTML and CSS. No build step, no framework, no JavaScript beyond a
four-line theme switch, no network assets, no backend. Every person, project, time, count and
status on every page is fake placeholder data. **Nothing in here is built**, and no number
reflects real attendance, progress or acceptance. This is material for Leo to pick a direction
from; W1 stays locked until he does.

Open [`index.html`](index.html) in a browser, or serve the folder
(`python3 -m http.server` from `design/mockups/`). Everything works over `file://` too.

---

## The three variants

| | What it is | Status |
|---|---|---|
| [`before/`](before/) | **Reconstruction** of the legacy look | reference only |
| [`a/`](a/) | **Direction A — "Glass Console evolved"** | credible alternative, lighter |
| [`b/`](b/) | **Direction B — Tuff Designs "Paper Desk"** | **default (W1 target), pending Leo override** |

Leo's scope update of 25 Dec 2026 makes **B the default production target**, so B is built out as
the real thing: four complete screens in light and dark, a full token system, and a component
state sheet. A stays as a credible alternative but is deliberately lighter. Either can still be
chosen — "default" means *where W1 starts if nobody says otherwise*, not a decision made for Leo.

### before/ — reconstruction, not a screenshot

The nine files in `before/css/` are byte-identical copies of the legacy
`frontend/src/styles/{tokens,base,components,decor}.css` and
`frontend/src/styles/views/{overview,projects,attendance,users,performance}.css`. The DOM
structure and class names are reproduced from the legacy components, so the floating glass pill
topbar, the 30px brand orb, the icon-only 9-tab segmented nav, the aurora wallpaper, `.view-grid`,
`.card`, `.stat` and `.pill` all behave as legacy had them.

Legacy had four tabs' worth of surface but not four of these screens, so two of the four pages are
*nearest-surface reconstructions* and each says so on the page:

| Page | Legacy surface reconstructed | Source component |
|---|---|---|
| Home | Overview tab — 4 stat tiles, Tonight roster, weekly lateness chart, goal risk rows | `OverviewView.tsx` |
| Project overview | Projects tab — one wide "Project condition" card over a topic grid. **Legacy had no per-project Overview page.** | `ProjectConditionView.tsx` |
| Reviews | **Legacy had no Reviews screen.** Nearest surface is Performance evaluations. | `PerformanceView.tsx` |
| Team | **Legacy had no Team screen.** Nearest surfaces are Attendance and Users. | `AttendanceView.tsx`, `UsersView.tsx` |

`before/mock.css` is the only non-legacy CSS in that folder. It adds the MOCKED / RECONSTRUCTION
labels, a `[data-theme="dark"]` block mirroring the legacy `prefers-color-scheme` dark block so
`?theme=dark` can be captured, static stand-ins for two things legacy computed in JS, and a
narrow-width containment block (see *Known issues fixed* below). The legacy look is unchanged.

### A vs B — what actually differs

|  | **A — Glass Console evolved** | **B — Paper Desk** |
|---|---|---|
| **Navigation model** | Floating glass pill topbar, capsule nav of 4 destinations, command-palette hint, user menu. Project workspace has a 5-tab sub-nav. Mobile: bottom bar of 5. | Persistent **left sidebar** (workspace, 5 destinations with counts, project shortcuts, user foot). Record pages add horizontal section tabs. Mobile: sidebar collapses to a compact top bar + menu button — no bottom bar. |
| **Type scale** | 17px body, 34/700 large title, 28/600 metric — roomy, iOS-ish | **14/20 body, 13/18 supporting, 28/36 page title, 24/30 figure** — noticeably denser |
| **Density** | Cards with 16px padding in a 2–4 column grid; one idea per card | Records and panels with 20px padding; dense tables, 3-line queue rows, split panes; more on screen per scroll |
| **Composition** | Home is a metric row over a card grid. Reviews is a queue of cards. | Home is an **editorial dashboard**: a wide "Needs you" queue column with a right rail of shift and sync facts. Project overview is a **record page** (identity header, accepted progress with denominators, evidence, history). Reviews is a **dense queue with a split detail pane**. Team is a **directory** of compact rows with filters. |
| **Palette** | Light `#f2f2f7` / velvet `#08070d`, blue accent, Sigma aurora wallpaper, 30px brand orb | Paper `#fbfcff` / velvet `#140d17`, **Paper Red** `#ec031d`, **no aurora and no orb** |
| **Materials** | Glass is chrome only; opaque 18px cards hold data | Shallow translucency on header and sidebar only; everything that holds text is opaque. Radius says what a thing is: record 20, action 12, field 10, chip 6 |
| **Status** | Capsule pill with a 6px dot | **6px rectangle** combining a word with a shape (tick / triangle / cross / square / outlined circle). Capsules are reserved for the one prominent action per view |

B is a different layout, navigation model, type scale, density and composition — not a recolour
of A.

---

## File map

```
design/mockups/
├── index.html                  every page, both themes, plus the screenshot gallery
├── README.md                   this file
├── before/                     RECONSTRUCTION of the legacy look
│   ├── home.html  project-overview.html  reviews.html  team.html
│   ├── mock.css                labels, dark-by-attribute, narrow-width containment
│   └── css/                    byte-identical copies of the legacy stylesheets
│       ├── tokens.css  base.css  components.css  decor.css
│       └── views/overview.css  projects.css  attendance.css  users.css  performance.css
├── a/                          Direction A — Glass Console evolved
│   ├── home.html  project-overview.html  reviews.html  team.html
│   ├── tokens.css  tokens.md  tokens.html
│   └── app.css
├── b/                          Direction B — Paper Desk  (DEFAULT W1 TARGET)
│   ├── home.html  project-overview.html  reviews.html  team.html
│   ├── components.html         component state sheet
│   ├── tokens.css  tokens.md  tokens.html
│   └── app.css
├── checks/
│   ├── contrast.py             WCAG 2.x ratios for every A and B token pair
│   ├── overflow.html           390px horizontal-overflow harness
│   └── shoot.sh                regenerates every screenshot
└── screenshots/                58 PNGs, listed below
```

## Tokens

Each direction has `tokens.css` (custom properties, light default, dark via
`[data-theme="dark"]` with a `prefers-color-scheme` fallback scoped so an explicit light choice
wins), `tokens.md` (the written system with measured contrast ratios) and `tokens.html` (rendered
swatches, light and dark side by side). `before/` reuses the legacy tokens as-is.

Because B is the W1 target it carries a **full** system — documented in
[`b/tokens.md`](b/tokens.md) and shown on [`b/tokens.html`](b/tokens.html):

- **Colour** — primitive ramp, then semantic roles, light and dark.
- **Type** — 6-step scale, 28/36 down to 12/16.
- **Spacing** — 4pt base, `--sp-1` 4 through `--sp-7` 40.
- **Radius** — record 20, action 12, field 10, chip 6, pill 999 (reserved).
- **Elevation** — `--e-0` flat (the default), `--e-1` sticky chrome, `--e-2` menus. Three steps,
  no more; dark mode swaps to a deeper black because a light shadow is invisible on velvet.
- **Motion** — `--dur-fast` 120ms, `--dur-base` 200ms, one entering easing, one exit easing,
  `--motion-slide` 6px. **`prefers-reduced-motion` is handled at the token layer**: the durations
  collapse to `0.01ms` and the travel to `0px` in `:root`, so every component stops at once.
- **Focus** — `--focus-width` 2px, `--focus-offset` 2px, `--focus` Paper Red in light and white in
  dark; `Highlight` under `forced-colors`.

## Component states (Direction B)

[`b/components.html`](b/components.html) shows every component in every state: buttons (default,
hover, focus, active, disabled, in primary / quiet / compact / link flavours), fields (default,
focus, invalid with an `aria-describedby` message, disabled, select, search), nav items (sidebar
and section tabs, default / hover / focus / current), status chips, queue rows (default, hover,
selected, focus), cards and panels at each elevation, and the **empty** and **loading skeleton**
states.

Hover and focus are forced on with `.is-hover`, `.is-focus`, `.is-active`, `.is-selected` and
`.is-disabled` so they appear in screenshots. Each forced class is declared in the *same selector
list* as the real `:hover` / `:focus-visible` / `:active` rule in `b/app.css`, so the sheet cannot
drift from shipped behaviour.

## Data and contracts

All data is obviously fake: "Sample Person A", "Placeholder Lead", "Demo Contributor", "Demo
Project Alpha", "Example Service Beta", "Placeholder Platform Gamma", "Sample Tool Delta".
Unknown values are written "— (mock)" and counts are shown with their denominator ("12 of 28") so
a figure can never be read as a measured rate. No real names, no real metrics, no emails, no IDs,
no secrets. No API shapes are shown anywhere; if one is added later the Viper contract stays
exact — header `X-Viper-Token`, envelope `{data, meta, error}`.

---

## Screenshots

58 PNGs in [`screenshots/`](screenshots/), named
`<variant>-<screen>-<W>x<H>-<theme>.png`. Regenerate with `bash checks/shoot.sh`.

| Set | Files | Sizes |
|---|---|---|
| `before` × {home, project-overview, reviews, team} | 16 | 1440×900 and 390×844, light and dark |
| `a` × {home, project-overview, reviews, team} | 16 | 1440×900 and 390×844, light and dark |
| `b` × {home, project-overview, reviews, team} | 16 | 1440×900 and 390×844, light and dark |
| `a-tokens-1440x900.png`, `a-tokens-1440x900-dark.png` | 2 | 1440×900 |
| `b-tokens-1440x900.png`, `b-tokens-1440x900-dark.png`, `b-tokens-390x844-light.png` | 3 | 1440×900 light/dark, 390×844 light |
| `b-components-1440x900-light.png`, `-dark.png`, `b-components-390x844-light.png` | 3 | 1440×900 light/dark, 390×844 light |
| `index-1440x900-light.png` | 1 | 1440×900 |

Capture command (`checks/shoot.sh`):

```
/usr/bin/google-chrome --headless=new --disable-gpu --hide-scrollbars \
  --force-prefers-reduced-motion --virtual-time-budget=3000 \
  --window-size=W,H --screenshot=OUT "file:///...page.html?theme=light"
```

`--force-prefers-reduced-motion` matters: without it the legacy `.tile` / `.view-enter` entrance
animations and A's aurora are caught mid-fade and the captures come out washed out.
`--virtual-time-budget=3000` lets layout settle before the frame is taken.

## Checks

- **Contrast** — `python3 checks/contrast.py` prints every A and B token pair with its WCAG 2.x
  ratio and a PASS/FAIL, and exits non-zero on any failure. **Currently 0 fails across 72 pairs.**
  Worst normal-text pair in B is 4.57:1 (white on the action red, needs 4.5); worst non-text pair
  is 3.19:1 (the control edge, needs 3.0). `--divider` hairlines sit below 3:1 deliberately —
  they are decorative rules, not component boundaries, so WCAG 1.4.11 does not apply; anything
  that *is* a control boundary uses `--field-edge`.
- **390px horizontal overflow** — open [`checks/overflow.html`](checks/overflow.html), which loads
  every page in a 390px iframe and reports `documentElement.scrollWidth`, naming the widest
  offending element when a page fails. Headless:
  `google-chrome --headless=new --allow-file-access-from-files --virtual-time-budget=25000 --dump-dom file://.../checks/overflow.html`.
  **Currently 0 fails across 32 page/theme combinations.**
- **Accessibility built in** — `lang="en"`, skip link, semantic landmarks, `aria-current` on the
  current nav item, table `caption` and `scope`, labels on every control, visible focus on
  everything focusable, status never carried by colour alone, and chart figures always paired with
  an accessible table of the same numbers including the denominator.

### Known issues fixed in this pass

1. **Washed-out captures** — screenshots are now taken with `--force-prefers-reduced-motion` and
   `--virtual-time-budget=3000`, so entrance animations land on their final frame.
2. **`before/` overflowed horizontally at 390** — the reconstruction banners quote source paths
   such as `frontend/src/components/ProjectConditionView.tsx`, which do not break, so the
   min-content floor of the collapsed `.view-grid` track grew to 511px. Fixed in `before/mock.css`
   only (`min-width: 0` on grid children, `overflow-wrap: anywhere` on the quoted paths, wrapping
   for `.section-header` / `.projects-toolbar` so "New project" and the status pills stop
   clipping). The legacy look is untouched, and the squashed 9-tab nav stays as an authentic
   legacy trait — `.topbar__nav` already scrolls on its own axis, so it never widens the document.
3. **Direction A project overview at 390** — the 5-tab sub-nav scrolled sideways and clipped
   "Activity" with no visible affordance; it now wraps onto a second line. The bottom bar was
   raised above the MOCKED strip and the content tail clearance increased to 136px so the end of
   the document no longer sits under fixed chrome.
4. **The MOCKED badge covered content** — it floated in the corner and landed on card text. It is
   now docked to the bottom edge: a tab at the right on desktop, a thin full-width strip below
   920 (A, `before`) / 860 (B), with page padding reserving the height. It stays visible in every
   screenshot at both sizes.

---

## Not built

Everything here is **Mocked**: planned and drawn, not implemented. No component in the app was
touched, no route exists, no data is read or written. Choosing a direction is Leo's call; this
folder exists so that call can be made from something concrete.
