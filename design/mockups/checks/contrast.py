#!/usr/bin/env python3
"""WCAG 2.x contrast ratios for the Direction A and Direction B token pairs.

Pure stdlib. Usage:  python3 checks/contrast.py
Prints every text/background pair that the mockups rely on, with its ratio and
a PASS/FAIL against 4.5:1 (normal text) or 3:1 (large text / non-text).

A token table is a sample, not a proof: the rendered-DOM spot checks in
checks/README-checks.md are the evidence for the shipped screens.
"""

def srgb(c):
    c = c / 255.0
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def hex2rgb(h):
    h = h.lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def over(fg, bg, alpha):
    """Composite an alpha colour over an opaque background."""
    f, b = hex2rgb(fg), hex2rgb(bg)
    return "#%02x%02x%02x" % tuple(round(alpha * f[i] + (1 - alpha) * b[i]) for i in range(3))


def lum(h):
    r, g, b = hex2rgb(h)
    return 0.2126 * srgb(r) + 0.7152 * srgb(g) + 0.0722 * srgb(b)


def ratio(a, b):
    la, lb = lum(a), lum(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


# ---------------------------------------------------------------------------
# Direction A — Glass Console evolved. WCAG substitutions from the skill's
# references/tokens-and-components.md §4 are already applied in a/tokens.css.
# ---------------------------------------------------------------------------
A_LIGHT_BG = "#ffffff"      # --surface
A_LIGHT_BG2 = "#f2f2f7"     # --bg / --surface-2
A_DARK_BG = "#1a1820"       # --surface
A_DARK_BG2 = "#08070d"      # --bg

A_PAIRS = [
    ("A light", "label on surface", "#000000", A_LIGHT_BG, 4.5),
    ("A light", "label on bg", "#000000", A_LIGHT_BG2, 4.5),
    ("A light", "label-secondary on surface", "#5f5f66", A_LIGHT_BG, 4.5),
    ("A light", "label-secondary on bg", "#5f5f66", A_LIGHT_BG2, 4.5),
    ("A light", "accent text on surface", "#0062cc", A_LIGHT_BG, 4.5),
    ("A light", "accent text on bg", "#0062cc", A_LIGHT_BG2, 4.5),
    ("A light", "on-accent on accent fill", "#ffffff", "#0062cc", 4.5),
    ("A light", "success pill text on 14% tint over surface",
     "#1c6e31", over("#248a3d", A_LIGHT_BG, 0.14), 4.5),
    ("A light", "success pill text on 14% tint over bg",
     "#1c6e31", over("#248a3d", A_LIGHT_BG2, 0.14), 4.5),
    ("A light", "warning pill text on 16% tint over surface",
     "#9a4500", over("#b25000", A_LIGHT_BG, 0.16), 4.5),
    ("A light", "warning pill text on 16% tint over bg",
     "#9a4500", over("#b25000", A_LIGHT_BG2, 0.16), 4.5),
    ("A light", "danger pill text on 14% tint over surface",
     "#ca0014", over("#d70015", A_LIGHT_BG, 0.14), 4.5),
    ("A light", "danger pill text on 22% tint over surface",
     "#b70012", over("#d70015", A_LIGHT_BG, 0.22), 4.5),
    ("A light", "neutral pill text on fill-2 over surface",
     "#5f5f66", over("#787880", A_LIGHT_BG, 0.12), 4.5),
    ("A light", "control border (non-text)", "#8a8a8e", A_LIGHT_BG, 3.0),
    ("A light", "divider/separator (decorative, 1.4.11 n/a)",
     over("#3c3c43", A_LIGHT_BG, 0.29), A_LIGHT_BG, 1.0),
    ("A light", "glass topbar text (glass 92% white over bg)",
     "#000000", over("#ffffff", A_LIGHT_BG2, 0.92), 4.5),
    ("A light", "glass topbar secondary text",
     "#5f5f66", over("#ffffff", A_LIGHT_BG2, 0.92), 4.5),

    ("A dark", "label on surface", "#ffffff", A_DARK_BG, 4.5),
    ("A dark", "label on bg", "#ffffff", A_DARK_BG2, 4.5),
    ("A dark", "label-secondary on surface", "#a9a9b4", A_DARK_BG, 4.5),
    ("A dark", "label-secondary on bg", "#a9a9b4", A_DARK_BG2, 4.5),
    ("A dark", "accent text on surface", "#4da3ff", A_DARK_BG, 4.5),
    ("A dark", "on-accent on accent fill", "#ffffff", "#0a6fd6", 4.5),
    ("A dark", "success pill text on 18% tint over surface",
     "#4fd971", over("#30d158", A_DARK_BG, 0.18), 4.5),
    ("A dark", "warning pill text on 18% tint over surface",
     "#ffb340", over("#ff9f0a", A_DARK_BG, 0.18), 4.5),
    ("A dark", "danger pill text on 18% tint over surface",
     "#ff6961", over("#ff453a", A_DARK_BG, 0.18), 4.5),
    ("A dark", "neutral pill text on fill-2 over surface",
     "#a9a9b4", over("#767680", A_DARK_BG, 0.24), 4.5),
    ("A dark", "control border (non-text)", "#6e6e74", A_DARK_BG, 3.0),
    ("A dark", "divider/separator (decorative, 1.4.11 n/a)",
     over("#545458", A_DARK_BG, 0.6), A_DARK_BG, 1.0),
    ("A dark", "glass topbar text (glass 92% #1c1c1e over bg)",
     "#ffffff", over("#1c1c1e", A_DARK_BG2, 0.92), 4.5),
    ("A dark", "glass topbar secondary text",
     "#a9a9b4", over("#1c1c1e", A_DARK_BG2, 0.92), 4.5),
]

# ---------------------------------------------------------------------------
# Direction B — Paper Desk, Paper Red colorway (+ its dark mode).
# ---------------------------------------------------------------------------
B_LIGHT_SURF = "#ffffff"
B_LIGHT_CANVAS = "#fbfcff"
B_LIGHT_SELECTED = "#fde7ea"
B_DARK_SURF = "#1d1322"
B_DARK_CANVAS = "#140d17"
B_DARK_SELECTED = "#3b1520"

B_PAIRS = [
    ("B light", "ink on surface", "#151922", B_LIGHT_SURF, 4.5),
    ("B light", "ink on canvas", "#151922", B_LIGHT_CANVAS, 4.5),
    ("B light", "ink on selected row", "#151922", B_LIGHT_SELECTED, 4.5),
    ("B light", "secondary on surface", "#4b5160", B_LIGHT_SURF, 4.5),
    ("B light", "secondary on canvas", "#4b5160", B_LIGHT_CANVAS, 4.5),
    ("B light", "link/ink-red on surface", "#d0021a", B_LIGHT_SURF, 4.5),
    ("B light", "link/ink-red on selected row", "#d0021a", B_LIGHT_SELECTED, 4.5),
    ("B light", "on-action white on action red", "#ffffff", "#ec031d", 4.5),
    ("B light", "success chip text on chip bg", "#067647", "#ecfdf3", 4.5),
    ("B light", "attention chip text on chip bg", "#92400e", "#fffbeb", 4.5),
    ("B light", "error chip text on chip bg", "#b91c1c", "#fef2f2", 4.5),
    ("B light", "neutral chip text on chip bg", "#4b5160", "#eef0f6", 4.5),
    ("B light", "field edge (non-text)", "#8a90a0", B_LIGHT_SURF, 3.0),
    ("B light", "divider (decorative, 1.4.11 n/a)", "#e4e8f2", B_LIGHT_SURF, 1.0),
    ("B light", "focus ring on surface (non-text)", "#d0021a", B_LIGHT_SURF, 3.0),
    ("B light", "focus ring on canvas (non-text)", "#d0021a", B_LIGHT_CANVAS, 3.0),
    ("B light", "disabled action label on wash", "#4b5160", "#eef0f6", 4.5),
    ("B light", "secondary on chrome glass over canvas",
     "#4b5160", over("#fbfcff", B_LIGHT_CANVAS, 0.92), 4.5),
    ("B light", "ink on chrome glass over canvas",
     "#151922", over("#fbfcff", B_LIGHT_CANVAS, 0.92), 4.5),
    ("B light", "link on surface-wash (nav hover)", "#d0021a", "#eef0f6", 4.5),

    ("B dark", "ink on surface", "#f7f4fa", B_DARK_SURF, 4.5),
    ("B dark", "ink on canvas", "#f7f4fa", B_DARK_CANVAS, 4.5),
    ("B dark", "ink on selected row", "#f7f4fa", B_DARK_SELECTED, 4.5),
    ("B dark", "secondary on surface", "#b9b0c2", B_DARK_SURF, 4.5),
    ("B dark", "secondary on canvas", "#b9b0c2", B_DARK_CANVAS, 4.5),
    ("B dark", "link coral on surface", "#ff6b7a", B_DARK_SURF, 4.5),
    ("B dark", "link coral on selected row", "#ff6b7a", B_DARK_SELECTED, 4.5),
    ("B dark", "on-action white on action red", "#ffffff", "#ec031d", 4.5),
    ("B dark", "success chip text on chip bg", "#75e0a7", "#0e2a1c", 4.5),
    ("B dark", "attention chip text on chip bg", "#fcd34d", "#422f0d", 4.5),
    ("B dark", "error chip text on chip bg", "#fca5a5", "#451a1a", 4.5),
    ("B dark", "neutral chip text on chip bg", "#b9b0c2", "#2a1f31", 4.5),
    ("B dark", "field edge (non-text)", "#6e6479", B_DARK_SURF, 3.0),
    ("B dark", "divider (decorative, 1.4.11 n/a)", "#3a2d43", B_DARK_SURF, 1.0),
    ("B dark", "focus ring on surface (non-text)", "#ffffff", B_DARK_SURF, 3.0),
    ("B dark", "focus ring on canvas (non-text)", "#ffffff", B_DARK_CANVAS, 3.0),
    ("B dark", "disabled action label on wash", "#b9b0c2", "#2a1f31", 4.5),
    ("B dark", "secondary on chrome glass over canvas",
     "#b9b0c2", over("#1d1322", B_DARK_CANVAS, 0.88), 4.5),
    ("B dark", "ink on chrome glass over canvas",
     "#f7f4fa", over("#1d1322", B_DARK_CANVAS, 0.88), 4.5),
    ("B dark", "link coral on surface-wash (nav hover)", "#ff6b7a", "#2a1f31", 4.5),
]


def main():
    worst = {}
    fails = 0
    for group, label, fg, bg, need in A_PAIRS + B_PAIRS:
        r = ratio(fg, bg)
        ok = r >= need
        fails += 0 if ok else 1
        worst.setdefault(group, (999, ""))
        if r < worst[group][0]:
            worst[group] = (r, label)
        print("%-8s %-52s %-9s on %-9s %6.2f  need %.1f  %s"
              % (group, label, fg, bg, r, need, "PASS" if ok else "FAIL"))
    print("\n-- worst pair per group --")
    for g, (r, label) in worst.items():
        print("%-8s %6.2f  %s" % (g, r, label))
    print("\n%d FAIL(s)" % fails)
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
