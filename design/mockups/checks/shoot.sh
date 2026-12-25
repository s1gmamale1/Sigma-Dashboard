#!/usr/bin/env bash
# Capture every mockup screenshot with headless Chrome.  MOCKED set, no network.
#
#   --force-prefers-reduced-motion  lands every entrance animation on its final
#       frame.  Without it the .tile / .view-enter / aurora keyframes are caught
#       mid-fade and the captures look washed out.
#   --virtual-time-budget=3000      lets fonts, layout and the (now instant)
#       animations settle before the frame is taken.
#
# Usage:  bash checks/shoot.sh [page-filter]
set -u
cd "$(dirname "$0")/.." || exit 1
ROOT="$PWD"
OUT="$ROOT/screenshots"
mkdir -p "$OUT"
CHROME=/usr/bin/google-chrome
FILTER="${1:-}"

shoot() { # shoot <relpath> <out-name> <W> <H> <theme>
  local rel="$1" name="$2" w="$3" h="$4" theme="$5"
  if [ -n "$FILTER" ] && [[ "$name" != *"$FILTER"* ]]; then return 0; fi
  if [ ! -f "$ROOT/$rel" ]; then echo "SKIP (missing) $rel"; return 0; fi
  "$CHROME" --headless=new --disable-gpu --no-sandbox --hide-scrollbars \
    --force-prefers-reduced-motion --virtual-time-budget=3000 \
    --window-size="$w,$h" --screenshot="$OUT/$name" \
    "file://$ROOT/$rel?theme=$theme" >/dev/null 2>&1
  if [ -f "$OUT/$name" ]; then echo "ok   $name"; else echo "FAIL $name"; fi
}

both() { # both <dir> <screen> — 1440x900 + 390x844, light + dark
  for t in light dark; do
    shoot "$1/$2.html" "$1-$2-1440x900-$t.png" 1440 900 "$t"
    shoot "$1/$2.html" "$1-$2-390x844-$t.png"   390  844 "$t"
  done
}

for s in home project-overview reviews team; do
  both before "$s"
  both a "$s"
  both b "$s"
done

shoot a/tokens.html      a-tokens-1440x900.png           1440 900 light
shoot a/tokens.html      a-tokens-1440x900-dark.png      1440 900 dark
shoot b/tokens.html      b-tokens-1440x900.png           1440 900 light
shoot b/tokens.html      b-tokens-1440x900-dark.png      1440 900 dark
shoot b/tokens.html      b-tokens-390x844-light.png       390 844 light
shoot b/components.html  b-components-1440x900-light.png 1440 900 light
shoot b/components.html  b-components-1440x900-dark.png  1440 900 dark
shoot b/components.html  b-components-390x844-light.png   390 844 light
shoot index.html         index-1440x900-light.png        1440 900 light

echo "--- dimensions ---"
python3 - "$OUT" <<'PY'
import os, struct, sys
d = sys.argv[1]
for f in sorted(os.listdir(d)):
    if not f.endswith('.png'):
        continue
    with open(os.path.join(d, f), 'rb') as fh:
        head = fh.read(24)
    w, h = struct.unpack('>II', head[16:24])
    print('%-42s %dx%d  %d bytes' % (f, w, h, os.path.getsize(os.path.join(d, f))))
PY
