import { useNavigate } from "react-router";
import { IconGear } from "./Icons";
import { THEME_LABELS, useTheme, withViewTransition } from "./theme";

export function Header() {
  const navigate = useNavigate();
  const [theme, toggleTheme] = useTheme();

  const go = (to: string) => withViewTransition(() => navigate(to));

  return (
    <header
      className="w-full px-6 md:px-10 py-4 flex items-center justify-between"
      style={{ borderBottom: "1px solid var(--hairline)" }}
    >
      <button
        type="button"
        onClick={() => go("/")}
        className="text-left bg-transparent border-0 p-0 cursor-pointer min-h-[44px] flex items-center gap-2.5"
        style={{
          color: "var(--ink)",
          fontFamily: "var(--font-display)",
          fontWeight: 400,
          fontSize: "20px",
          letterSpacing: "-0.01em",
        }}
      >
        <span
          className="w-2.5 h-2.5 rounded-full idle-node-dot"
          style={{ backgroundColor: "var(--sage-mint)", boxShadow: "0 0 12px var(--sage-mint)" }}
          aria-hidden="true"
        />
        <span>TraceLens</span>
      </button>

      <div className="flex items-center gap-4">
        <span
          className="hidden sm:inline-flex items-center px-3 py-1 text-xs"
          style={{
            backgroundColor: "var(--surface)",
            border: "1px solid var(--hairline)",
            borderRadius: "var(--radius-pill)",
            color: "var(--sage-mint)",
          }}
        >
          Universal RAG · 5 sources
        </span>

        <button
          type="button"
          onClick={() => go("/sources")}
          aria-label="Manage sources"
          className="bg-transparent border-0 p-0 cursor-pointer min-h-[44px] min-w-[44px] flex items-center justify-center"
          style={{ color: "var(--muted)" }}
        >
          <IconGear width={18} height={18} />
        </button>

        <button
          type="button"
          onClick={toggleTheme}
          aria-label={`Current theme: ${THEME_LABELS[theme]}. Click to switch theme`}
          className="px-3 py-1.5 cursor-pointer min-h-[40px] inline-flex items-center gap-1.5 text-xs"
          style={{
            backgroundColor: "var(--surface)",
            border: "1px solid var(--hairline)",
            borderRadius: "var(--radius-pill)",
            color: "var(--ink)",
          }}
        >
          <span aria-hidden="true">◐</span>
          <span>{THEME_LABELS[theme]}</span>
        </button>
      </div>
    </header>
  );
}
