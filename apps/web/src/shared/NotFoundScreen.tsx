import { useNavigate } from "react-router";
import { withViewTransition } from "./theme";

export function NotFoundScreen() {
  const navigate = useNavigate();

  return (
    <main className="px-6 py-20 mx-auto w-full max-w-[600px]">
      <div className="ui-card p-8 space-y-4">
        <span
          className="inline-block px-3 py-1 text-xs font-citation rounded-full"
          style={{ backgroundColor: "var(--surface-badge)", color: "var(--sage-mint)" }}
        >
          404
        </span>
        <h1 className="font-display text-4xl m-0" style={{ color: "var(--ink)" }}>
          Page not found
        </h1>
        <p className="m-0 text-sm" style={{ color: "var(--muted)" }}>
          The route you requested does not exist in Clarion. Return home to ask a question or inspect your indexed sources.
        </p>
        <div className="flex flex-wrap items-center gap-2 pt-2">
          <button
            type="button"
            onClick={() => withViewTransition(() => navigate("/"))}
            className="btn-primary-pill"
          >
            Go home
          </button>
          <button
            type="button"
            onClick={() => withViewTransition(() => navigate("/sources"))}
            className="btn-tertiary-pill"
          >
            View sources
          </button>
        </div>
      </div>
    </main>
  );
}
