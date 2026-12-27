import { Link } from "react-router-dom";
export default function NotFoundPage() {
  return <section className="record"><h1 className="page-title">Page not found</h1><p className="support">That address is not available.</p><Link className="action action--quiet" to="/">Back to Home</Link></section>;
}
