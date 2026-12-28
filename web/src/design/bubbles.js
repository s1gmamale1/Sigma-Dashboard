/* Tuff Designs — Glass Console: ambient bubble field.
   Drop-in, dependency-free WebGL. No network, no libraries, one canvas.

   Each bubble is a fragment-shader glass sphere on its own quad: a smooth
   analytic silhouette with a calm wobble, four soft sliding rim lights over a
   continuous iridescent sweep of the 9-stop warm palette, a curved white
   crescent reflection upper-left, a tinted bounce hugging the lower-right rim,
   a soft coloured glow just inside the lower edge, and a soft coloured bloom
   spilling outward from the rim. The field drifts gently; nothing spins.

   The shader source below is the owner-approved build, byte for byte.

   Usage (plain HTML):
     <div class="bubbles" id="bubbles"></div>
     <script src="bubbles.js"></script>
     <script>TuffBubbles.mountBubbles(document.getElementById("bubbles"));</script>

   mountBubbles(host, opts) -> { canvas, supported, setTheme, setTime, resume,
                                 render, destroy }
     opts.bubbles  array of {d,x,y,full,float,delay,ph} in CSS px, or a
                   function (w, h) => array. Omit for the ambient default.
     opts.theme    "dark" | "light" | "auto". "auto" (the default) resolves
                   like assets/tokens.css: html[data-theme] wins, otherwise
                   prefers-color-scheme, defaulting to light. A theme change
                   redraws a still frame, so reduced motion follows it too.
     opts.haloAlpha  1 bakes the outward bloom into alpha, for transparent
                   stills. See "Baking a still" at the foot of this file.
     opts.width / opts.height  fixed canvas size instead of measuring the host.
     opts.dprCap   device-pixel-ratio ceiling (default 1.75).

   Behaviour: decorative only (aria-hidden, pointer-events none, behind
   content); prefers-reduced-motion renders one still frame; no WebGL — or a
   shader that will not compile — renders nothing at all, never a fake disc;
   the loop pauses while the tab is hidden; setTime() pins one field's clock
   without touching any other field's; destroy() drops the canvas, the GL
   objects, the listeners and the animation frame.
*/
(function (root) {
  "use strict";

  /* Quad half-size = HALO radii, so the sphere is 2/(2*HALO) of the quad and
     the outward halo is guaranteed to reach zero before the quad edge. */
  var BUBBLE_HALO = 1.62;

  /* A baked still is the whole quad, so the sphere is this fraction of the
     image. size = diameter / STILL_RATIO. */
  var STILL_RATIO = 0.6173;

  var BUBBLE_VS = `
attribute vec2 aPos;
uniform vec2 uCenter;
uniform float uHalf;
uniform vec2 uRes;
varying vec2 vUv;
void main(){
  vUv = aPos;
  vec2 p = uCenter + aPos * uHalf;
  vec2 c = (p / uRes) * 2.0 - 1.0;
  gl_Position = vec4(c.x, -c.y, 0.0, 1.0);
}`;

  var BUBBLE_FS = `
precision highp float;
varying vec2 vUv;

uniform float uT;          /* clamped clock, seconds */
uniform float uPhase;      /* per-bubble time phase */
uniform vec4  uAng;        /* rim light angles, integrated in JS */
uniform float uHalo;       /* quad half-size in radii */
uniform float uRadPx;      /* sphere radius in device px (for AA) */
uniform float uOpacity;
uniform float uLight;       /* 0 = dark theme, 1 = light theme */
uniform float uHaloAlpha;   /* 1 = bake the halo into alpha (PNG stills) */
uniform float uDrift;       /* shared palette-ring drift */

const float TAU = 6.2831853;
/* the reflected "window" sits upper-left; screen y grows downward, so an
   upper-left point is (x<0, y<0) and its angle is about -2.35 rad */
const float REFL_A = -2.35;

/* --- the 9-stop warm ramp, sampled as a closed ring with smoothstep ----- */
vec3 palStop(float i){
  if (i < 0.5) return vec3(1.000, 0.604, 0.059);  /* #ff9a0f amber  */
  if (i < 1.5) return vec3(0.914, 0.573, 0.169);  /* #e9922b burnt  */
  if (i < 2.5) return vec3(1.000, 0.522, 0.471);  /* #ff8578 salmon */
  if (i < 3.5) return vec3(1.000, 0.392, 0.416);  /* #ff646a coral  */
  if (i < 4.5) return vec3(0.937, 0.388, 0.541);  /* #ef638a rose   */
  if (i < 5.5) return vec3(0.737, 0.510, 0.953);  /* #bc82f3 violet */
  if (i < 6.5) return vec3(0.506, 0.525, 0.780);  /* #8186c7 peri   */
  if (i < 7.5) return vec3(0.404, 0.655, 1.000);  /* #67a7ff azure  */
  return vec3(0.596, 0.682, 0.918);               /* #98aeea l-peri */
}
vec3 palette(float t){
  float x = fract(t) * 9.0;
  float i = floor(x);
  float s = smoothstep(0.0, 1.0, fract(x));
  return mix(palStop(i), palStop(mod(i + 1.0, 9.0)), s);
}

/* --- smooth 3D value noise (never square hash cells) ------------------- */
float h31(vec3 p){
  return fract(sin(dot(p, vec3(127.1, 311.7, 74.7))) * 43758.5453123);
}
float vnoise(vec3 p){
  vec3 i = floor(p), f = fract(p);
  f = f * f * (3.0 - 2.0 * f);
  float n000 = h31(i + vec3(0.0, 0.0, 0.0)), n100 = h31(i + vec3(1.0, 0.0, 0.0));
  float n010 = h31(i + vec3(0.0, 1.0, 0.0)), n110 = h31(i + vec3(1.0, 1.0, 0.0));
  float n001 = h31(i + vec3(0.0, 0.0, 1.0)), n101 = h31(i + vec3(1.0, 0.0, 1.0));
  float n011 = h31(i + vec3(0.0, 1.0, 1.0)), n111 = h31(i + vec3(1.0, 1.0, 1.0));
  return mix(mix(mix(n000, n100, f.x), mix(n010, n110, f.x), f.y),
             mix(mix(n001, n101, f.x), mix(n011, n111, f.x), f.y), f.z);
}

/* --- silhouette wobble, as a SMOOTH 2D OUTLINE ------------------------- */
/* The old version solved for a displaced 3D surface with three fixed-point
   steps; the solve is only C0 across the quad and it showed as a jagged
   silhouette and blotchy shading. The outline is now an analytic function of
   the screen angle alone, built from INTEGER angular harmonics so it closes
   seamlessly at ±pi. Σ = 0.046 (±4.6% of radius), time coefficients
   0.72-1.42 rad/s (periods ~4.4-8.7s) — the same calm breathing as before. */
const float DISP_SUM = 0.046;
float outline(float a, float t){
  return 0.016 * sin(2.0 * a + t * 0.72)
       + 0.013 * sin(3.0 * a - t * 0.95 + 2.1)
       + 0.011 * sin(1.0 * a + t * 1.20 + 4.4)
       + 0.006 * sin(4.0 * a - t * 1.42 + 1.0);
}
float wrapA(float x){ return atan(sin(x), cos(x)); }

/* gaussian helper, used for every soft lobe below */
float gau(float x, float s){ return exp(-(x * x) / (2.0 * s * s)); }

/* chroma lift around luma — four differently-hued arcs blend toward grey, so
   the dark theme needs its hues pushed back out or the rim reads as pewter */
vec3 sat(vec3 c, float k){
  float l = dot(c, vec3(0.299, 0.587, 0.114));
  return max(mix(vec3(l), c, k), vec3(0.0));
}

void main(){
  float t = uT + uPhase;
  vec2 pp = vUv * uHalo;              /* screen point in radii */
  float r = length(pp);
  float a = atan(pp.y, pp.x);
  float a01 = a / TAU + 0.5;

  /* --- geometry: smooth analytic outline, normal derived from it -------- */
  float d0  = outline(a, t);
  float R   = 1.0 + d0;               /* the wobbled silhouette radius */
  float wob = clamp(d0 / DISP_SUM, -1.0, 1.0);

  float u  = clamp(r / R, 0.0, 1.0);  /* 0 centre -> 1 silhouette */
  float nz = sqrt(max(1.0 - u * u, 0.0));
  float f  = 1.0 - nz;                /* fresnel: 0 at centre, 1 at the edge */
  float fres = f * f;                 /* the smooth falloff colour lives in */
  float e  = max(1.0 - u, 0.0);       /* inward distance from the outline */
  vec3  pos = vec3(pp, nz * R);

  /* A small bubble needs a proportionally fatter edge or it is a bare ring:
     ride the rim width on the pixel radius, 15px bubbles up to 90px ones. */
  float small = smoothstep(90.0, 18.0, uRadPx);
  float rimW  = mix(0.078, 0.155, small) * (1.0 + 0.10 * wob);
  float coreW = mix(0.017, 0.036, small);
  float glow  = exp(-e / rimW);       /* the soft exponential falloff inward */
  float core  = exp(-e / coreW);      /* the crisp outline sitting in it */

  /* --- iridescence: ONE continuous sweep of the 9 stops around the rim --- */
  /* The warp is a single very-low-frequency noise octave (cells ~1.3 radii)
     at a small amplitude, so hues flow around the edge instead of patching.
     Nothing samples noise across the whole palette any more. */
  float warp = vnoise(vec3(pp * 0.75, t * 0.05)) - 0.5;
  float hueT = a01 + 0.20 * f + t * 0.016 + uDrift + 0.085 * warp;
  vec3  iri   = palette(hueT);
  vec3  iriIn = palette(hueT + 0.055);

  /* --- the four sliding rim lights: gentle brightenings of that edge ----- */
  vec4 per   = vec4(4.4, 6.0, 5.0, 7.2);
  vec4 pof   = vec4(0.0, 2.1, 4.0, 1.2);
  vec4 lhue  = vec4(0.444, 0.0, 0.333, 0.556);
  vec4 ldrf  = vec4(0.007, -0.005, 0.006, -0.008);
  vec4 gain  = vec4(1.10, 0.95, 0.86, 0.74);

  float lum = 0.0;
  vec3  lcol = vec3(0.0);
  for (int i = 0; i < 4; i++){
    float I = 0.5 + 0.5 * sin(TAU * t / per[i] + pof[i]);
    I = 0.10 + 0.90 * pow(I, 2.2);          /* shaped, so the four stay apart */
    float sg = 0.16 + 0.44 * I;
    float g = gau(wrapA(a - uAng[i]), sg) * I * gain[i];
    lum  += g;
    lcol += palette(lhue[i] + ldrf[i] * t + uDrift) * g;
  }
  float lit     = clamp(lum, 0.0, 1.0);
  vec3  litCol  = lcol / max(lum, 1e-4);
  vec3  rimHue  = sat(mix(iri, litCol, clamp(lum * 0.75, 0.0, 0.55)), 1.34);
  float bright  = 0.52 + 1.46 * lum;
  float whiteC  = smoothstep(0.62, 1.30, lum);   /* a soft white core at peaks */

  /* the white core is what bleached the rim to pewter: keep it on the thin
     outline only and let the glow stay the palette hue */
  vec3 rim = rimHue * (glow * 1.00 + core * 0.52) * bright
           + rimHue * glow * whiteC * 0.34
           + vec3(1.0) * core * whiteC * 0.42;

  /* --- reflection: a curved crescent upper-left ------------------------- */
  float dR  = wrapA(a - REFL_A);
  float ru  = mix(0.70, 0.62, small);
  /* a crescent is WIDE in angle and THIN in radius — the old wide-in-both
     lobe was the grey smudge. The soft shoulder only feathers its edges. */
  float cres  = gau(dR, 0.52) * gau(u - ru, mix(0.055, 0.095, small));
  float soft  = gau(dR, 0.80) * gau(u - ru + 0.10, mix(0.150, 0.210, small));
  float refl  = cres * 1.00 + soft * 0.18;

  /* --- the bounce: a faint CURVED COLOURED reflection near the lower-right
     rim. It replaces the old second glint, which sat at u=0.52 (well inside
     the sphere), was narrow in angle and white — i.e. a grey blob. This one
     follows the rim: wide in angle, thin in radius, tinted from the ring. */
  float bounce = gau(wrapA(a - 0.62), 0.46)
               * gau(u - mix(0.845, 0.800, small), mix(0.050, 0.075, small));
  vec3  bncCol = sat(palette(hueT + 0.42), 1.22);

  /* --- a faint, perfectly smooth coloured glow just inside the lower edge.
     Two gaussians only — no noise anywhere in it, so it cannot blotch. */
  float lowG = gau(wrapA(a - 1.5708), 0.98)
             * gau(u - mix(0.78, 0.74, small), mix(0.19, 0.24, small));
  vec3  lowCol = sat(palette(hueT + 0.10), 1.28);

  /* --- a faint directional depth shade (light bounces off the lower right) */
  float depth = dot(vec2(cos(a), sin(a)), vec2(0.60, 0.80)) * 0.5 + 0.5;

  /* ---------- dark theme: a clear glass shell on velvet ----------------- */
  /* The centre carries almost nothing — colour lives in the fresnel falloff,
     so there are no blotches in the middle and the page shows through. */
  vec3 inner = sat(iriIn, 1.38) * fres * (0.31 + 0.21 * depth);
  vec3 col = inner
           + lowCol * lowG * (0.26 + 0.14 * lit)
           + rim
           + bncCol * bounce * 0.62
           + vec3(0.95, 0.97, 1.00) * refl * 0.82;
  col = 1.0 - exp(-col);              /* ~linear while dim; only peaks go pale */
  col += (h31(vec3(gl_FragCoord.xy, t)) - 0.5) / 255.0;   /* dither vs banding */
  col = max(col, vec3(0.0));

  /* --- silhouette coverage: one smooth analytic edge, anti-aliased ------- */
  float sd  = r - R;
  float px  = 1.0 / max(uRadPx, 1.0);
  float cov = 1.0 - smoothstep(-1.15 * px, 1.15 * px, sd);

  /* --- the outward bloom: a soft coloured glow around the bubble ---------
     Three exponentials — a core that hugs the rim, the body of the bloom and a
     faint outer veil — summed and normalised to 1.0 at the silhouette, then
     closed by ONE smoothstep window that reaches exactly zero at 0.50 radii.
     The quad is 1.62 radii, so the bloom dies well inside it with no cut.
     The profile is monotonic from the rim outwards (no ring), carries no noise
     term at all, and wears the rim's own hue, so the bloom is the edge's
     iridescence spilling outward rather than a second coloured object. */
  float o  = max(sd, 0.0);
  float bl = (0.56 * exp(-o / 0.070)
            + 0.82 * exp(-o / 0.170)
            + 0.46 * exp(-o / 0.340)) / 1.84;
  float ha = bl * (1.0 - smoothstep(0.08, 0.50, o));
  vec3  hc = rimHue * (0.34 + 0.66 * lit) * 0.52 * ha;
  float hcM = max(max(hc.r, hc.g), hc.b);

  /* dark alpha is the film's own brightness, so a dim interior lets the page
     through and a burning arc covers it. A PNG stores STRAIGHT alpha, so each
     layer needs alpha >= its own peak channel or un-premultiplying clips it. */
  float colM = max(max(col.r, col.g), col.b);
  vec3  dRgb = col * cov + hc * (1.0 - cov);
  float dAl  = clamp(0.03 + colM * 0.97, 0.0, 1.0) * cov
             + clamp(hcM, 0.0, 1.0) * (1.0 - cov);

  /* ---------- light theme: a clean soap bubble on a light page ----------- */
  /* Straight palette hues composited with their own alpha — nothing is mixed
     toward grey, so the bubble never flattens into a pale disc. The edge is a
     saturated-but-soft iridescent band, the reflection is bright white, and a
     faint coloured inner shading gives the interior depth. */
  vec3  tintCol = clamp(iriIn, 0.0, 1.0);
  float tintA   = cov * (0.030 + 0.36 * fres + 0.15 * fres * depth);
  vec3  edgeCol = clamp(mix(iri, vec3(1.0), whiteC * 0.45), 0.0, 1.0);
  float edgeA   = cov * clamp(glow * (0.44 + 0.62 * lum) + core * 0.52, 0.0, 0.90);
  /* the crescent stays bright white; its shoulder is dropped almost entirely
     here, or the whole interior washes out to a flat pale disc */
  float reflA   = cov * clamp(cres * 0.88 + soft * 0.07, 0.0, 0.90);
  vec3  halHue  = hc / max(hcM, 1e-4);
  /* the same bloom, softer: scaled, never clamped — a ceiling here would flatten
     the inner half of the profile into a disc and put a hard ring on a light page */
  float halA    = clamp(hcM, 0.0, 1.0) * 0.40 * (1.0 - cov);
  /* the same coloured bounce, kept very faint here — the light bubble already
     has a bright interior and only needs the curve hinted */
  vec3  bncL    = clamp(bncCol, 0.0, 1.0);
  float bncA    = cov * clamp(bounce * 0.19, 0.0, 0.22);

  vec3  lRgb = tintCol * tintA;                      /* premultiplied build-up */
  float lAl  = tintA;
  lRgb = bncL * bncA      + lRgb * (1.0 - bncA);     lAl = bncA + lAl * (1.0 - bncA);
  lRgb = edgeCol * edgeA  + lRgb * (1.0 - edgeA);    lAl = edgeA + lAl * (1.0 - edgeA);
  lRgb = vec3(1.0) * reflA + lRgb * (1.0 - reflA);   lAl = reflA + lAl * (1.0 - reflA);
  lRgb = lRgb + halHue * halA * (1.0 - lAl);         lAl = lAl + halA * (1.0 - lAl);

  vec3  rgb  = mix(dRgb, lRgb, uLight) * uOpacity;
  float aOut = mix(dAl,  lAl,  uLight) * uOpacity;
  aOut = max(aOut, uHaloAlpha * max(max(rgb.r, rgb.g), rgb.b));
  gl_FragColor = vec4(rgb, clamp(aOut, 0.0, 1.0));
}`;

  /* --- the ambient default layout ---------------------------------------
     Two large bubbles peeking in from the left and right gutters, partly off
     canvas, plus a few small ones in a band along the bottom. Diameters,
     offsets and the sample's float periods/phases are the approved ones: at
     1440x900 this returns the approved list exactly, and it scales gently
     from there. The gutter bubbles stay anchored to the left/right edges and
     the small ones hang off the bottom edge, so the middle of the canvas
     stays clear; the gutter pair still reaches ~100px past the edge of a
     1280 content column, where the opaque cards cover it. Narrow viewports
     keep one gutter bubble and two small ones.

     This assumes a full-page host whose bottom strip is free (the approved
     page: content ends at y 834 of 900). On a short host, or any layout with
     content hard against the bottom edge, pass opts.bubbles instead. */
  function defaultLayout(w, h) {
    var s = Math.min(Math.max(Math.min(w / 1440, h / 900), 0.55), 1.3);
    var narrow = w < 760;

    var dL = Math.round(300 * s);                       /* left gutter */
    var dR = Math.round(224 * s);                       /* right gutter */
    var list = [
      { d: dL, x: Math.round(-0.40 * dL), y: Math.round(0.491 * h),
        full: false, float: 24, delay: 0, ph: 0.0 }
    ];
    if (!narrow) {
      list.push({ d: dR, x: Math.round(w - 0.482 * dR), y: Math.round(0.167 * h),
                  full: false, float: 26, delay: 1.3, ph: 11.3 });
    }

    /* fromLeft / fromRight: the bubble's own LEFT edge measured from that
       side. fromBottom: the bubble's own TOP edge measured up from the
       bottom edge, so a small bubble hangs below the fold instead of
       climbing a diameter into the content. */
    var smalls = [
      { d: 56, fromLeft: 96,   fromBottom: 62, float: 18, delay: 2.6, ph: 23.7 },
      { d: 34, fromLeft: 176,  fromBottom: 38, float: 20, delay: 3.9, ph: 5.1  },
      { d: 86, fromRight: 280, fromBottom: 78, float: 22, delay: 1.3, ph: 17.4 },
      { d: 30, fromRight: 144, fromBottom: 38, float: 19, delay: 2.6, ph: 29.2 }
    ];
    if (narrow) smalls = [smalls[0], smalls[3]];
    for (var i = 0; i < smalls.length; i++) {
      var b = smalls[i], d = Math.round(b.d * s);
      list.push({
        d: d,
        x: Math.round(b.fromLeft !== undefined
              ? b.fromLeft * s
              : w - b.fromRight * s),
        y: Math.round(h - b.fromBottom * s),
        full: true, float: b.float, delay: b.delay, ph: b.ph
      });
    }
    return list;
  }

  /* --- one field = one canvas + N bubbles on it --------------------------- */
  function bubbleField(canvas, getList, opt) {
    var gl = canvas.getContext("webgl", {
      alpha: true, premultipliedAlpha: true, antialias: false,
      preserveDrawingBuffer: true, depth: false
    });
    if (!gl) return null;
    /* every GL object is held so dispose() can delete it explicitly: the
       context-loss extension is optional and may not be there */
    var vsh = null, fsh = null, prog = null, buf = null;
    function sh(type, src) {
      var s = gl.createShader(type);
      gl.shaderSource(s, src); gl.compileShader(s);
      if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) {
        var info = gl.getShaderInfoLog(s);
        gl.deleteShader(s);
        throw new Error("bubble shader: " + info);
      }
      return s;
    }
    function teardown() {
      if (prog) {
        if (vsh) gl.detachShader(prog, vsh);
        if (fsh) gl.detachShader(prog, fsh);
        gl.deleteProgram(prog); prog = null;
      }
      if (vsh) { gl.deleteShader(vsh); vsh = null; }
      if (fsh) { gl.deleteShader(fsh); fsh = null; }
      if (buf) { gl.deleteBuffer(buf); buf = null; }
    }
    try {
      vsh = sh(gl.VERTEX_SHADER, BUBBLE_VS);
      fsh = sh(gl.FRAGMENT_SHADER, BUBBLE_FS);
      prog = gl.createProgram();
      gl.attachShader(prog, vsh);
      gl.attachShader(prog, fsh);
      gl.linkProgram(prog);
      if (!gl.getProgramParameter(prog, gl.LINK_STATUS))
        throw new Error("bubble link: " + gl.getProgramInfoLog(prog));
    } catch (e) {
      /* a compile or link failure rolls all the way back: the caller drops
         the canvas and the field behaves exactly like "no WebGL" */
      teardown();
      throw e;
    }
    gl.useProgram(prog);

    buf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.bufferData(gl.ARRAY_BUFFER,
      new Float32Array([-1,-1, 1,-1, -1,1, -1,1, 1,-1, 1,1]), gl.STATIC_DRAW);
    var aPos = gl.getAttribLocation(prog, "aPos");
    gl.enableVertexAttribArray(aPos);
    gl.vertexAttribPointer(aPos, 2, gl.FLOAT, false, 0, 0);

    var U = {};
    ["uCenter","uHalf","uRes","uT","uPhase","uAng","uHalo","uRadPx",
     "uOpacity","uLight","uHaloAlpha","uDrift"].forEach(function (k) {
      U[k] = gl.getUniformLocation(prog, k);
    });
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);   /* premultiplied source-over */

    var dpr = Math.min(root.devicePixelRatio || 1, opt.dprCap || 1.75);
    var cssW = 0, cssH = 0;

    function resize() {
      var w = opt.measure().w, h = opt.measure().h;
      if (w === cssW && h === cssH) return false;
      cssW = w; cssH = h;
      canvas.style.width = w + "px";
      canvas.style.height = h + "px";
      canvas.width = Math.max(1, Math.round(w * dpr));
      canvas.height = Math.max(1, Math.round(h * dpr));
      gl.viewport(0, 0, canvas.width, canvas.height);
      return true;
    }

    function render(t, ang, light, drift) {
      var grew = resize();
      var list = getList(cssW, cssH, grew);
      gl.useProgram(prog);
      gl.clearColor(0, 0, 0, 0);
      gl.clear(gl.COLOR_BUFFER_BIT);
      gl.uniform2f(U.uRes, canvas.width, canvas.height);
      gl.uniform1f(U.uT, t);
      gl.uniform4f(U.uAng, ang[0], ang[1], ang[2], ang[3]);
      gl.uniform1f(U.uHalo, BUBBLE_HALO);
      gl.uniform1f(U.uLight, light);
      gl.uniform1f(U.uDrift, drift);
      gl.uniform1f(U.uHaloAlpha, opt.haloAlpha || 0);
      for (var i = 0; i < list.length; i++) {
        var b = list[i];
        var R = b.d / 2;
        var half = R * BUBBLE_HALO * dpr;
        /* A gentle organic drift, not a pure up-down sine: two incommensurate
           lobes per axis off the sample's float period, so each bubble wanders
           instead of bobbing. Peak excursion ~8px vertical, ~5px horizontal. */
        var dx = 0, dy = 0;
        if (b.float) {
          var tt = t + b.delay;
          var w0 = 6.2831853 / b.float;
          dy = -5.0 * Math.cos(w0 * tt) - 3.0 * Math.sin(w0 * 0.61 * tt + 1.3);
          dx =  3.2 * Math.sin(w0 * 0.77 * tt + 0.7) + 2.0 * Math.cos(w0 * 0.43 * tt + 2.4);
        }
        gl.uniform2f(U.uCenter, (b.x + R + dx) * dpr, (b.y + R + dy) * dpr);
        gl.uniform1f(U.uHalf, half);
        gl.uniform1f(U.uRadPx, R * dpr);
        gl.uniform1f(U.uPhase, b.ph);
        gl.uniform1f(U.uOpacity, light > 0.5
          ? (b.full ? 1.0 : 0.88) : (b.full ? 1.0 : 0.94));
        gl.drawArrays(gl.TRIANGLES, 0, 6);
      }
    }

    function dispose() {
      teardown();
      /* WEBGL_lose_context is the only way to hand the context itself back,
         and it is optional — the deletes above are what always happens */
      var lose = gl.getExtension("WEBGL_lose_context");
      if (lose) lose.loseContext();
    }
    return { render: render, dispose: dispose, gl: gl };
  }

  /* --- the shared clamped clock ------------------------------------------ */
  /* Rim-light slide speeds at ~0.6x the recipe: slow, mixed directions. */
  var BUBBLE_OM = [0.31, -0.41, 0.50, -0.28];
  /* The still frame reduced motion shows: a moment with the rim lights apart. */
  var STILL_T = 6.4;

  var mounted = [];
  var clock = 0;
  var angles = [0, 0, 0, 0];
  var raf = 0, last = 0;

  function setClock(s) {
    clock = s;
    for (var i = 0; i < 4; i++) angles[i] = BUBBLE_OM[i] * s;
  }
  function renderAll() {
    var drift = (clock % 32) / 32;          /* one shared palette ring drift */
    for (var i = 0; i < mounted.length; i++) mounted[i].draw(clock, drift);
  }
  function wantsFrames() {
    for (var i = 0; i < mounted.length; i++) if (mounted[i].animate) return true;
    return false;
  }
  function frame(now) {
    /* clamped clock: a stalled frame or a returning tab must not teleport */
    var dt = Math.min((now - last) / 1000, 0.033);
    if (dt < 0) dt = 0;
    last = now;
    clock += dt;
    for (var i = 0; i < 4; i++) angles[i] += BUBBLE_OM[i] * dt;
    renderAll();
    raf = root.requestAnimationFrame(frame);
  }
  function startLoop() {
    if (raf || !wantsFrames()) return;
    if (root.document && root.document.hidden) return;
    last = root.performance ? root.performance.now() : Date.now();
    raf = root.requestAnimationFrame(frame);
  }
  function stopLoop() {
    if (raf) root.cancelAnimationFrame(raf);
    raf = 0;
  }

  /* One document-level visibility listener for the whole module: a hidden tab
     burns no frames, and a returning one resumes without a time jump. */
  var visBound = false;
  function onVisibility() {
    if (root.document.hidden) stopLoop(); else startLoop();
  }
  function bindVisibility() {
    if (visBound) return;
    root.document.addEventListener("visibilitychange", onVisibility);
    visBound = true;
  }
  function unbindVisibility() {
    if (!visBound || mounted.length) return;
    root.document.removeEventListener("visibilitychange", onVisibility);
    visBound = false;
  }

  /* --- theme resolution --------------------------------------------------
     "auto" resolves the way assets/tokens.css does: an explicit
     html[data-theme] wins, and with no attribute the OS preference decides,
     defaulting to light. A still frame (reduced motion, or a pinned clock)
     has no loop to pick a change up on the next tick, so one document-level
     observer and one colour-scheme listener redraw when nothing is running. */
  var schemeMQ = root.matchMedia ? root.matchMedia("(prefers-color-scheme: dark)") : null;
  function autoLight() {
    var dt = root.document.documentElement.getAttribute("data-theme");
    if (dt === "light") return 1;
    if (dt === "dark") return 0;
    return schemeMQ && schemeMQ.matches ? 0 : 1;
  }
  var themeObs = null, schemeBound = false;
  function onThemeChange() { if (!raf) renderAll(); }
  function bindTheme() {
    if (!themeObs && root.MutationObserver) {
      themeObs = new root.MutationObserver(onThemeChange);
      themeObs.observe(root.document.documentElement,
        { attributes: true, attributeFilter: ["data-theme"] });
    }
    if (!schemeBound && schemeMQ) {
      if (schemeMQ.addEventListener) schemeMQ.addEventListener("change", onThemeChange);
      else if (schemeMQ.addListener) schemeMQ.addListener(onThemeChange);
      schemeBound = true;
    }
  }
  function unbindTheme() {
    if (mounted.length) return;
    if (themeObs) { themeObs.disconnect(); themeObs = null; }
    if (schemeBound && schemeMQ) {
      if (schemeMQ.removeEventListener) schemeMQ.removeEventListener("change", onThemeChange);
      else if (schemeMQ.removeListener) schemeMQ.removeListener(onThemeChange);
      schemeBound = false;
    }
  }

  function mountBubbles(host, opts) {
    opts = opts || {};
    if (!host) throw new Error("mountBubbles: no host element");

    var cs = root.getComputedStyle(host);
    if (cs.position === "static") host.style.position = "relative";

    var canvas = root.document.createElement("canvas");
    canvas.setAttribute("aria-hidden", "true");
    canvas.style.cssText =
      "position:absolute;left:0;top:0;display:block;pointer-events:none;z-index:0;";

    var measure = function () {
      return {
        w: Math.max(1, Math.round(opts.width || host.clientWidth || root.innerWidth || 1)),
        h: Math.max(1, Math.round(opts.height || host.clientHeight || root.innerHeight || 1))
      };
    };

    /* the caller's list wins; otherwise the ambient default, recomputed only
       when the canvas actually changes size */
    var custom = opts.bubbles;
    var cache = null, cacheW = 0, cacheH = 0;
    function getList(w, h, grew) {
      if (Array.isArray(custom)) return custom;
      if (typeof custom === "function") {
        if (!cache || grew || w !== cacheW || h !== cacheH) {
          cache = custom(w, h); cacheW = w; cacheH = h;
        }
        return cache;
      }
      if (!cache || grew || w !== cacheW || h !== cacheH) {
        cache = defaultLayout(w, h); cacheW = w; cacheH = h;
      }
      return cache;
    }

    /* no WebGL, or a shader that will not compile: no bubbles, no fake disc.
       The stub keeps the whole API so a caller never branches on it. */
    function unsupported() {
      return { canvas: null, supported: false,
               setTheme: function () {}, setTime: function () {},
               resume: function () {}, render: function () {},
               destroy: function () {} };
    }

    host.appendChild(canvas);
    var field;
    try {
      field = bubbleField(canvas, getList, {
        measure: measure, haloAlpha: opts.haloAlpha, dprCap: opts.dprCap
      });
    } catch (e) {
      field = null;
      if (root.console && root.console.warn) root.console.warn(String(e && e.message || e));
    }
    if (!field) {
      host.removeChild(canvas);
      return unsupported();
    }

    var theme = opts.theme || "auto";
    function light() {
      if (theme === "light") return 1;
      if (theme === "dark") return 0;
      return autoLight();
    }

    /* setTime() pins THIS field's clock. The module clock is shared, and a
       second animating field keeps it moving, so a pinned instance has to
       carry its own time and its own rim-light angles or the next frame
       walks it forward. */
    var pinned = null, pinAng = [0, 0, 0, 0];

    var inst = {
      animate: false,
      draw: function (t, drift) {
        var ang = angles;
        if (pinned !== null) { t = pinned; drift = (pinned % 32) / 32; ang = pinAng; }
        field.render(t, ang, light(), drift);
      }
    };
    mounted.push(inst);
    bindVisibility();
    bindTheme();

    var mq = root.matchMedia ? root.matchMedia("(prefers-reduced-motion: reduce)") : null;

    function applyMotion() {
      /* reduced motion substitutes a still frame, not a slowed animation */
      if (pinned !== null || (mq && mq.matches)) {
        inst.animate = false;
        if (pinned === null) setClock(STILL_T);
        if (!wantsFrames()) stopLoop();
        renderAll();
      } else {
        inst.animate = true;
        startLoop();
      }
    }
    function onMQ() { applyMotion(); }
    if (mq && mq.addEventListener) mq.addEventListener("change", onMQ);
    else if (mq && mq.addListener) mq.addListener(onMQ);

    var ro = null;
    function onResize() { renderAll(); }
    if (root.ResizeObserver) {
      ro = new root.ResizeObserver(function () { if (!inst.animate) renderAll(); });
      ro.observe(host);
    } else {
      root.addEventListener("resize", onResize);
    }

    applyMotion();

    return {
      canvas: canvas,
      supported: true,
      setTheme: function (t) { theme = t || "auto"; renderAll(); },
      /* deterministic captures: pin this field's clock and redraw */
      setTime: function (s) {
        pinned = Number(s) || 0;
        for (var k = 0; k < 4; k++) pinAng[k] = BUBBLE_OM[k] * pinned;
        inst.animate = false;
        if (!wantsFrames()) stopLoop();
        renderAll();
      },
      /* release a pinned clock and animate again (unless reduced motion) */
      resume: function () { pinned = null; applyMotion(); },
      render: function () { renderAll(); },
      destroy: function () {
        var i = mounted.indexOf(inst);
        if (i >= 0) mounted.splice(i, 1);
        if (mq && mq.removeEventListener) mq.removeEventListener("change", onMQ);
        else if (mq && mq.removeListener) mq.removeListener(onMQ);
        if (ro) ro.disconnect(); else root.removeEventListener("resize", onResize);
        if (canvas.parentNode) canvas.parentNode.removeChild(canvas);
        field.dispose();
        if (!wantsFrames()) stopLoop();
        unbindVisibility();
        unbindTheme();
      }
    };
  }

  /* --- baking a transparent still for mockup tools ------------------------
     Mockup canvases (Vellum, Figma, a slide) want a PNG, not a live canvas.
     Mount one bubble alone on a transparent page with haloAlpha: 1, which
     forces alpha >= the layer's own peak channel so the outward bloom is
     carried by the alpha channel instead of being lost when the PNG is
     un-premultiplied. Then screenshot with a transparent background.

       var size = 768;                       // the square image you want
       var d = size * STILL_RATIO;           // the sphere inside it (0.6173)
       var still = mountBubbles(host, {
         width: size, height: size, theme: "dark", haloAlpha: 1,
         bubbles: [{ d: d, x: (size - d) / 2, y: (size - d) / 2,
                     full: true, float: 0, delay: 0, ph: 0 }]
       });
       still.setTime(3.4);                   // any phase; 3.4 / 11.9 / 24.6 read well

     In the mockup tool place the PNG in a SQUARE rectangle, not an ellipse,
     and add no drop shadow — the bloom is already in the image. To show a
     sphere of diameter D, the rectangle is D / 0.6173 across, i.e. about
     1.62 * D, centred on where you want the sphere.
  */
  var api = {
    mountBubbles: mountBubbles,
    defaultLayout: defaultLayout,
    BUBBLE_HALO: BUBBLE_HALO,
    STILL_RATIO: STILL_RATIO,
    STILL_T: STILL_T
  };
  root.TuffBubbles = api;
  if (typeof module === "object" && module.exports) module.exports = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
