/**
 * Types for `./bubbles.js` — the frozen Glass Console ambient bubble field
 * (tuff-designs-glass-console/assets/bubbles.js, copied byte for byte; its
 * sha256 is recorded in the stage receipt). The file itself is a UMD script
 * that attaches `TuffBubbles` to `globalThis`, so importing it is a side
 * effect and the API is read off `window`.
 *
 * Nothing here may drift from that file: these declarations describe it, they
 * do not configure it.
 */

export interface BubbleSpec {
  /** Sphere diameter in CSS px. */
  d: number;
  /** Top-left of the sphere's bounding box, in CSS px within the host. */
  x: number;
  y: number;
  /** Fully present (small bubbles) rather than sitting back (gutter pair). */
  full?: boolean;
  /** Float period in seconds; 0 pins it. */
  float?: number;
  delay?: number;
  ph?: number;
}

export type BubbleTheme = "auto" | "light" | "dark";

export interface BubbleFieldHandle {
  canvas: HTMLCanvasElement | null;
  /** false when WebGL is unavailable or the shader will not build: every
   *  method is then a no-op and no canvas is in the DOM. */
  supported: boolean;
  setTheme(theme: BubbleTheme): void;
  /** Pin this field's clock, in seconds, and redraw. Deterministic. */
  setTime(seconds: number): void;
  resume(): void;
  render(): void;
  destroy(): void;
}

export interface BubbleOptions {
  bubbles?: BubbleSpec[] | ((w: number, h: number) => BubbleSpec[]);
  theme?: BubbleTheme;
  width?: number;
  height?: number;
  haloAlpha?: number;
  dprCap?: number;
}

export interface TuffBubblesApi {
  mountBubbles(host: HTMLElement, opts?: BubbleOptions): BubbleFieldHandle;
  defaultLayout(w: number, h: number): BubbleSpec[];
  BUBBLE_HALO: number;
  STILL_RATIO: number;
  STILL_T: number;
}

declare global {
  interface Window {
    TuffBubbles?: TuffBubblesApi;
  }
}
