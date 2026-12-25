# Direction B tokens — Tuff Designs "Paper Desk", Paper Red (MOCKED)

Direction B is the **default W1 target, pending Leo override**, so this is written as a token
system meant to be implemented rather than a palette sketch. Nothing here is wired to the app yet.

- Rendered: [`tokens.html`](tokens.html) — swatches, type specimens, spacing, radius, elevation,
  motion and focus, light and dark side by side.
- States: [`components.html`](components.html) — every component in each of its states.
- Source of truth for the style:
  `/workspace/sigma-rebuild/src/tuff/skills/tuff-designs-paper-desk/` (SKILL.md and
  `assets/tokens.css`). Every colour below is the skill's own Paper Red value; the only additions
  are the `neutral`, `sidebar`, `canvas-wash`, elevation, motion and focus roles the skill does
  not name.
- Every ratio in this file was computed by [`../checks/contrast.py`](../checks/contrast.py)
  (`python3 checks/contrast.py`). Run it to reproduce; it exits non-zero on any failure.

## Layers

1. **Primitive** — a named ramp (`--p-*`). No meaning attached.
2. **Semantic** — the role a value plays (`--surface`, `--secondary`, `--link`, `--attention`,
   `--field-edge`). Components only ever reference this layer.
3. **Component** — geometry, type, spacing, elevation, motion, focus.

Light is the default. Dark comes from `[data-theme="dark"]`, with a `prefers-color-scheme: dark`
fallback scoped as `:root:not([data-theme="light"])` so an explicit light choice always wins. Each
page reads `?theme=dark` / `?theme=light` from the query string in a 4-line inline script — that is
the only JavaScript in the mockups.

---

## 1. Primitive colour

| Token | Value | Note |
|---|---|---|
| `--p-paper` / `--p-sheet` | `#FBFCFF` / `#FFFFFF` | light canvas / light surface |
| `--p-ink` / `--p-ink-60` | `#151922` / `#4B5160` | light primary / supporting text |
| `--p-rule` / `--p-edge` / `--p-wash` | `#E4E8F2` / `#8A90A0` / `#EEF0F6` | rule, control edge, wash |
| `--p-red-action` | `#EC031D` | Paper Red action fill |
| `--p-red-ink` | `#D0021A` | Paper Red as text / focus ring |
| `--p-red-pressed` | `#B00218` | pressed |
| `--p-red-wash` | `#FDE7EA` | light selected row |
| `--p-coral` | `#FF6B7A` | dark-mode link |
| `--p-velvet` / `--p-velvet-sheet` | `#140D17` / `#1D1322` | dark canvas / dark surface |
| `--p-velvet-wash` / `--p-velvet-rule` / `--p-velvet-edge` | `#2A1F31` / `#3A2D43` / `#6E6479` | |
| `--p-velvet-row` | `#3B1520` | dark selected row |
| `--p-chalk` / `--p-chalk-60` | `#F7F4FA` / `#B9B0C2` | dark primary / supporting text |
| `--p-green` / `--p-green-bg` | `#067647` / `#ECFDF3` | light success |
| `--p-amber` / `--p-amber-bg` | `#92400E` / `#FFFBEB` | light attention |
| `--p-crimson` / `--p-crimson-bg` | `#B91C1C` / `#FEF2F2` | light error |
| `--p-green-d` / `--p-green-bg-d` | `#75E0A7` / `#0E2A1C` | dark success |
| `--p-amber-d` / `--p-amber-bg-d` | `#FCD34D` / `#422F0D` | dark attention |
| `--p-crimson-d` / `--p-crimson-bg-d` | `#FCA5A5` / `#451A1A` | dark error |

## 2. Semantic colour

| Role | Light | Dark | Used for |
|---|---|---|---|
| `--canvas` | `#FBFCFF` | `#140D17` | page floor |
| `--surface` | `#FFFFFF` | `#1D1322` | records, panels, tables — every surface that holds text |
| `--surface-wash` | `#EEF0F6` | `#2A1F31` | hover, sticky table head, neutral chip ground |
| `--sidebar` | `#FFFFFF` | `#1D1322` | sidebar base under the translucency |
| `--selected` | `#FDE7EA` | `#3B1520` | selected row / current nav item wash |
| `--chrome-glass` | `#FBFCFF` @ 92% | `#1D1322` @ 88% | **chrome only**: header and sidebar |
| `--chrome-edge` | `#FFFFFF` @ 70% | `#F7F4FA` @ 8% | 1px inner highlight on chrome |
| `--ink` | `#151922` | `#F7F4FA` | primary text |
| `--secondary` | `#4B5160` | `#B9B0C2` | supporting text, overlines, captions, disabled labels |
| `--link` | `#D0021A` | `#FF6B7A` | links, current nav item, selection indicator, bar fill |
| `--action` / `--on-action` | `#EC031D` / `#FFFFFF` | `#EC031D` / `#FFFFFF` | prominent action fill |
| `--action-hover` / `--action-pressed` | `#D0021A` / `#B00218` | `#D0021A` / `#D0021A` | |
| `--divider` | `#E4E8F2` | `#3A2D43` | decorative 1px rules |
| `--field-edge` | `#8A90A0` | `#6E6479` | control boundaries (field, quiet button) |
| `--focus` | `#D0021A` | `#FFFFFF` | the focus ring |
| `--success` / `--success-bg` | `#067647` / `#ECFDF3` | `#75E0A7` / `#0E2A1C` | accepted, filed, healthy |
| `--attention` / `--attention-bg` | `#92400E` / `#FFFBEB` | `#FCD34D` / `#422F0D` | waiting, late, missing |
| `--error` / `--error-bg` | `#B91C1C` / `#FEF2F2` | `#FCA5A5` / `#451A1A` | blocked, behind, no show |
| `--neutral` / `--neutral-bg` | `#4B5160` / `#EEF0F6` | `#B9B0C2` / `#2A1F31` | not started, off |

`--chrome-glass` collapses to `--surface` under `prefers-reduced-transparency`,
`prefers-contrast: more` and `forced-colors`.

## 3. Type scale — 14/20 base, denser than Direction A

| Token | Size / line | Weight | Used for |
|---|---|---|---|
| `--fs-page-title` | 28 / 36 | 700, -0.01em | the one page title (24/30 below 860) |
| `--fs-figure` | 24 / 30 | 700 tabular | a figure, always printed with its denominator |
| `--fs-section` | 18 / 24 | 600 | panel and record heads |
| `--fs-body` | 14 / 20 | 400 / 600 | body, rows, tables, fields, buttons |
| `--fs-support` | 13 / 18 | 400 | metadata, captions, denominators |
| `--fs-micro` | 12 / 16 | 400 / 700 | chips, overlines (caps, +0.06em) |

System stack: `system-ui, -apple-system, "Segoe UI", Roboto, sans-serif`. Numbers in any column
that is compared down a page use `font-variant-numeric: tabular-nums`.

## 4. Spacing, geometry

- **Spacing**, 4pt base: `--sp-1` 4 · `--sp-2` 8 · `--sp-3` 12 · `--sp-4` 16 · `--sp-5` 20 ·
  `--sp-6` 28 · `--sp-7` 40. `--sp-5` is the record padding and the gap between surfaces;
  `--sp-3` is the gap inside a row.
- **Radius**: `--r-record` 20 (record / panel) · `--r-action` 12 (compact action, nav item) ·
  `--r-field` 10 (boxed field) · `--r-chip` 6 (status chip) · `--r-pill` 999, **reserved for the
  one prominent action in a view**. A status chip is a 6px rectangle, never a capsule — that is
  what stops it reading as a button.
- **Frame**: `--sidebar-w` 256, `--workarea-max` 1192. Sidebar collapses to a top bar + menu
  button below 860.

## 5. Elevation

| Token | Light | Dark | Used for |
|---|---|---|---|
| `--e-0` | `none` | `none` | records, panels, tables — **the default** |
| `--e-1` | `0 1px 2px rgba(21,25,34,.06), 0 1px 1px rgba(21,25,34,.04)` | `0 1px 2px rgba(0,0,0,.40)` | sticky chrome |
| `--e-2` | `0 6px 16px rgba(21,25,34,.10), 0 2px 4px rgba(21,25,34,.06)` | `0 8px 24px rgba(0,0,0,.55), 0 2px 6px rgba(0,0,0,.40)` | menus, popovers — the ceiling |
| `--e-inset-top` | `inset 0 1px var(--chrome-edge)` | same | 1px highlight along the top of chrome |

Paper is a flat material: a record is told apart by its 1px `--divider`, not by a drop shadow.
There is no step above `--e-2`. In dark mode a light shadow is invisible, so e-1 and e-2 switch to
a deeper black rather than being dropped.

## 6. Motion

| Token | Value | Used for |
|---|---|---|
| `--dur-fast` | 120ms | a state flip the pointer caused (hover, selection wash) |
| `--dur-base` | 200ms | something entering or leaving |
| `--ease` | `cubic-bezier(.2, .6, .2, 1)` | standard / entering |
| `--ease-exit` | `cubic-bezier(.4, 0, 1, 1)` | leaving |
| `--motion-slide` | 6px | the whole travel budget for an entering row |
| `--motion-scale` | 1 | records never scale |

**Reduced motion is handled at the token layer**: under `prefers-reduced-motion: reduce` the
`:root` block sets `--dur-fast` and `--dur-base` to `0.01ms` and `--motion-slide` to `0px`, so
every component built on these tokens stops at once instead of each one opting out separately.
The loading skeleton's sheen is additionally cancelled outright, and its bars stay visible, so the
loading state never disappears when motion is off. Screenshots are captured with Chrome's
`--force-prefers-reduced-motion`, which is why nothing is caught mid-animation.

## 7. Focus

| Token | Value |
|---|---|
| `--focus-width` | `2px` |
| `--focus-offset` | `2px` |
| `--focus` | `#D0021A` light / `#FFFFFF` dark |
| `--focus-ring` | `var(--focus-width) solid var(--focus)` |

One ring everywhere, applied through `:focus-visible`. Rows and nav items use a **negative**
offset so the ring sits inside the row rather than overlapping the one above. Under
`forced-colors: active` the ring, the current-nav indicator and the bar fills all switch to
`Highlight`.

## 8. Contrast

Measured by `../checks/contrast.py`. All 42 Direction B pairs pass; worst normal-text pair is
**4.57:1** (white on the action red), worst non-text pair is **3.19:1** (control edge, needs 3:1).

### Light

| Pair | Ratio | Needs |
|---|---|---|
| `--ink` on `--surface` / `--canvas` | 17.59 / 17.14 | 4.5 |
| `--ink` on `--selected` | 14.90 | 4.5 |
| `--secondary` on `--surface` / `--canvas` | 7.94 / 7.74 | 4.5 |
| `--link` on `--surface` | 5.67 | 4.5 |
| `--link` on `--selected` (current nav item) | 4.80 | 4.5 |
| `--link` on `--surface-wash` (nav hover) | 4.97 | 4.5 |
| `--on-action` white on `--action` | **4.57** | 4.5 |
| `--success` on `--success-bg` | 5.40 | 4.5 |
| `--attention` on `--attention-bg` | 6.84 | 4.5 |
| `--error` on `--error-bg` | 5.91 | 4.5 |
| `--neutral` on `--neutral-bg` (also the disabled label) | 6.97 | 4.5 |
| `--ink` / `--secondary` on chrome glass over canvas | 17.14 / 7.74 | 4.5 |
| `--field-edge` on `--surface` (non-text) | **3.19** | 3.0 |
| `--focus` on `--surface` / `--canvas` (non-text) | 5.67 / 5.52 | 3.0 |

### Dark

| Pair | Ratio | Needs |
|---|---|---|
| `--ink` on `--surface` / `--canvas` | 16.50 / 17.53 | 4.5 |
| `--ink` on `--selected` | 14.67 | 4.5 |
| `--secondary` on `--surface` / `--canvas` | 8.60 / 9.14 | 4.5 |
| `--link` coral on `--surface` | 6.54 | 4.5 |
| `--link` coral on `--selected` | 5.81 | 4.5 |
| `--link` coral on `--surface-wash` (nav hover) | 5.70 | 4.5 |
| `--on-action` white on `--action` | **4.57** | 4.5 |
| `--success` on `--success-bg` | 9.50 | 4.5 |
| `--attention` on `--attention-bg` | 8.86 | 4.5 |
| `--error` on `--error-bg` | 7.82 | 4.5 |
| `--neutral` on `--neutral-bg` (also the disabled label) | 7.51 | 4.5 |
| `--ink` / `--secondary` on chrome glass over canvas | 16.65 / 8.68 | 4.5 |
| `--field-edge` on `--surface` (non-text) | 3.22 | 3.0 |
| `--focus` white on `--surface` / `--canvas` (non-text) | 17.97 / 19.10 | 3.0 |

### Deliberately below 3:1

`--divider` (1.23 light, 1.40 dark) is a decorative hairline, not a UI component boundary, so WCAG
1.4.11 does not apply to it. Anything that *is* a control boundary uses `--field-edge` instead.

### Two standing rules

- **Status is never colour alone.** Every chip carries a word *and* a shape: tick = accepted,
  triangle = needs attention, cross = blocked, square = not started, outlined circle = **absence of
  a record**. An absence is always outlined so it can never be mistaken for a measured value.
- **No opacity dimming on a live record.** Disabled controls use `--surface-wash` plus
  `--secondary` text (6.97:1 light, 7.51:1 dark) rather than a fade, so the label stays readable.
  Archived or inactive records get a flat surface and a readable chip, never `opacity: .6`.
