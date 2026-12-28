import { Link } from "react-router-dom";

import { BubbleField } from "../app/BubbleField";

/**
 * The generic not-found screen. It is also what a refused project shows, so it
 * says nothing about whether the record exists — and it renders no shell
 * chrome, which is why it carries its own panel, aurora and bubble field.
 */
export default function NotFoundPage() {
  return (
    <main className="app-shell notfound">
      <BubbleField />
      <section className="record notfound__panel">
        <span className="sigma-orb" aria-hidden="true" />
        <h1 className="page-title">Page not found</h1>
        <p className="support">That address is not available.</p>
        <Link className="action action--quiet" to="/">
          Back to Home
        </Link>
      </section>
    </main>
  );
}
