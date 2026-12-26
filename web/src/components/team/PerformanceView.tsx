import { PendingSection } from "../../app/AppShell";

import "./team.css";

/**
 * Performance has no W2 shape to draw yet — ratings and goals land in W3 — so
 * it uses the shell's shared pending section rather than inventing a layout
 * for data nobody has specified.
 */
export function PerformanceView() {
  return (
    <PendingSection
      overline="Ratings and goals"
      title="Performance"
      waits="the W3 performance and goals API"
    />
  );
}
