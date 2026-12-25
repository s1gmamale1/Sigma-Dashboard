# Direction A tokens — "Glass Console evolved" (MOCKED)

Static mockup tokens. Nothing here is wired to the app; this is a proposal for Leo to pick
from. Rendered swatches: [`tokens.html`](tokens.html). Source of truth for the style:
`/workspace/sigma-rebuild/src/tuff/skills/tuff-designs-glass-console/`.

Three layers:

1. **Primitive** — a named ramp (`--p-*` greys and hues, `--s-*` Sigma aurora). No meaning.
2. **Semantic** — the role a colour plays (`--surface`, `--label-secondary`, `--accent-text`,
   `--success-text`, `--border-control`). Components only ever reference these.
3. **Component** — geometry, type, spacing and motion (`--r-card`, `--fs-body`, `--sp-4`,
   `--dur-snappy`).

Light is the default. Dark comes from `[data-theme="dark"]`, with a
`prefers-color-scheme: dark` fallback scoped as `:root:not([data-theme="light"])` so an
explicit light choice always wins. Each mockup page reads `?theme=dark` / `?theme=light`
from the query string in a 4-line inline script and sets `data-theme` — that is the only
JavaScript in the mockups.

## 1. Primitives

| Token | Light hex | Notes |
|---|---|---|
| `--p-white` / `--p-black` | `#FFFFFF` / `#000000` | |
| `--p-gray-05` | `#F2F2F7` | page floor |
| `--p-gray-40` | `#8A8A8E` | control borders |
| `--p-gray-55` | `#5F5F66` | secondary text (substitution) |
| `--p-ink-10` | `#1A1820` | dark card surface |
| `--p-ink-05` | `#262430` | dark nested surface |
| `--p-ink-soft` | `#A9A9B4` | dark secondary text (substitution) |
| `--p-ink-dim` | `#6E6E74` | dark control border (substitution) |
| `--p-blue-50 / 60 / 40 / 55` | `#007AFF` / `#0062CC` / `#4DA3FF` / `#0A6FD6` | fill / light text / dark text / dark fill |
| `--p-green-50 / 60 / 40 / 35` | `#248A3D` / `#1C6E31` / `#30D158` / `#4FD971` | |
| `--p-orange-50 / 60 / 40 / 35` | `#B25000` / `#9A4500` / `#FF9F0A` / `#FFB340` | |
| `--p-red-50 / 60 / 70 / 40 / 35` | `#D70015` / `#CA0014` / `#B70012` / `#FF453A` / `#FF6961` | |
| `--s-amber / coral / rose / violet / azure / velvet` | `#FF9A0F` `#FF646A` `#EF638A` `#BC82F3` `#67A7FF` `#08070D` | brand ramp — orb, aurora, progress, one gradient |

## 2. Semantic roles

| Role | Light | Dark | Used for |
|---|---|---|---|
| `--bg` | `#F2F2F7` | `#08070D` | page floor behind the aurora |
| `--surface` | `#FFFFFF` | `#1A1820` | opaque cards, tables, every data surface |
| `--surface-2` | `#F2F2F7` | `#262430` | queue items, nested rows |
| `--glass-fill` | `#FFF` @ 92% | `#1C1C1E` @ 92% | **chrome only**: floating topbar, mobile bottom bar |
| `--label` | `#000000` | `#FFFFFF` | primary text |
| `--label-secondary` | `#5F5F66` | `#A9A9B4` | metadata, eyebrows, captions |
| `--label-tertiary` | `#8A8A8E` | `#6E6E74` | non-text decoration only |
| `--separator` | `rgba(60,60,67,.29)` | `rgba(84,84,88,.6)` | decorative hairlines |
| `--border-control` | `#8A8A8E` | `#6E6E74` | input / toggle / outlined-button borders |
| `--accent` | `#007AFF` | `#0A84FF` | indicators, dots, chart bars (never small text) |
| `--accent-text` | `#0062CC` | `#4DA3FF` | links, ghost-button labels |
| `--accent-fill` | `#0062CC` | `#0A6FD6` | primary button fill, paired with `--on-accent` white |
| `--success` / `--success-text` | `#248A3D` / `#1C6E31` | `#30D158` / `#4FD971` | tint / pill label |
| `--warning` / `--warning-text` | `#B25000` / `#9A4500` | `#FF9F0A` / `#FFB340` | tint / pill label |
| `--danger` / `--danger-text` | `#D70015` / `#CA0014` | `#FF453A` / `#FF6961` | tint / pill label |
| `--neutral-text` | `#5F5F66` | `#A9A9B4` | neutral pill on `--fill-2` |

## 3. Component values

Unchanged from the Glass Console source:

- Radii: card **18**, control **12**, tile **20**, pill **999**.
- Spacing (8pt): 4 · 8 · 12 · 16 · 24 · 32 · 48.
- App max width **1320**, gutter **32** (16 at ≤920).
- Type: large title **34/700** (-0.016em), title **22/600**, metric **28/600** tabular,
  body **17**, callout 16, subhead 15, footnote 13, caption 12 caps +0.05em. System stack.
- Status pill: 24 tall, 10px side padding, 13/600, 6px dot, 14–18% tint of its own colour.
- Motion: `--dur-snappy` 280ms and `--dur-smooth` 400ms on the source `linear()` springs,
  plus emphasized-decelerate arrivals. `prefers-reduced-motion` drops every animation.

## 4. Contrast notes

Measured with WCAG 2.x relative luminance by `../checks/contrast.py` (run it to reproduce).
The substitutions below are exactly the ones the Glass Console skill documents in
`references/tokens-and-components.md` §4, applied here **from day one** rather than retrofitted.

| Pair | Source ratio | Token used here | Ratio |
|---|---|---|---|
| secondary text on `--surface`, light | 3.44 | `#5F5F66` | **6.33** |
| secondary text on `--bg`, light | — | `#5F5F66` | **5.68** |
| accent as text, light | 4.02 | `#0062CC` | **5.80** |
| white on accent fill, light | 4.02 | on `#0062CC` | **5.80** |
| accent as text, dark | — | `#4DA3FF` | **6.69** |
| white on accent fill, dark | — | on `#0A6FD6` | **4.93** |
| success pill text on its 14% tint | 3.69 | `#1C6E31` | **5.31** (4.77 when the tint sits on `--bg`) |
| warning pill text on its 16% tint | 4.15 | `#9A4500` | **5.20** (4.70 on `--bg`) |
| danger pill text on its 14% tint | 4.16 | `#CA0014` | **4.60** |
| danger pill text on a 22% tint | 3.58 | `#B70012` | **4.62** |
| neutral pill text on `--fill-2` | 3.24 | `#5F5F66` | **5.51** |
| control border, light / dark | 1.71 / 1.61 | `#8A8A8E` / `#6E6E74` | **3.44** / **3.47** (non-text, ≥3:1) |
| secondary text on glass topbar, light / dark | — | `#5F5F66` / `#A9A9B4` | **6.28** / **7.46** |

Not required to meet 3:1, and deliberately left as the source has them:

- `--separator` hairlines (1.71 light / 1.61 dark). They are decorative dividers, not UI
  component boundaries, so WCAG 1.4.11 does not apply. Anything that is a control boundary
  uses `--border-control` instead.

Two further rules carried over from the skill:

- **No opacity dimming on live cards.** An archived or inactive record gets a flat card, a
  secondary-colour title and a readable "Archived" chip — never `opacity: .6`. Opacity dimming
  is reserved for genuinely `disabled` controls.
- **Status is never colour alone.** Every pill carries its word, and unknown states
  (`No record`, `Not connected`, `Not yet due`) use an outlined pill so an absence never
  reads as a value.
