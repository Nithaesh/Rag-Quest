import { useNavigate } from "react-router";
import { IconGear } from "./Icons";
import { NotificationBell } from "./NotificationBell";
import { THEME_LABELS, useTheme, withViewTransition } from "./theme";

interface HeaderProps {
  onOpenHistory?: () => void;
}

export function Header({ onOpenHistory }: HeaderProps) {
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
        className="text-left bg-transparent border-0 p-0 cursor-pointer min-h-[44px] flex items-center gap-2.5 group"
        style={{
          color: "var(--ink)",
          fontFamily: "var(--font-display)",
          fontWeight: 500,
          fontSize: "20px",
          letterSpacing: "-0.02em",
        }}
      >
        <svg
          width="22"
          height="22"
          viewBox="0 0 24 24"
          fill="none"
          aria-hidden="true"
          className="transition-transform duration-500 group-hover:rotate-45"
        >
          <circle cx="12" cy="12" r="9" stroke="var(--sage-mint)" strokeWidth="1.5" strokeOpacity="0.6" />
          <circle cx="12" cy="12" r="4" fill="var(--sage-mint)" />
          <path d="M12 2v4M12 18v4M2 12h4M18 12h4" stroke="var(--sage-mint)" strokeWidth="1.5" strokeLinecap="round" />
        </svg>
        <span>Clarion</span>
      </button>

      <div className="flex items-center gap-2 sm:gap-3">
        <span
          className="hidden md:inline-flex items-center gap-2 px-3 py-1 text-xs"
          style={{
            backgroundColor: "var(--surface)",
            border: "1px solid var(--hairline)",
            borderRadius: "var(--radius-pill)",
            color: "var(--sage-mint)",
          }}
        >
          <span className="w-1.5 h-1.5 rounded-full idle-node-dot" style={{ backgroundColor: "var(--sage-mint)" }} aria-hidden="true" />
          Multi-source engine ready
        </span>

        {onOpenHistory && (
          <button
            type="button"
            onClick={onOpenHistory}
            aria-label="Open run history and command palette (Ctrl+K)"
            className="hidden sm:inline-flex items-center gap-1.5 px-3 py-1.5 cursor-pointer min-h-[40px] text-xs"
            style={{
              backgroundColor: "var(--surface)",
              border: "1px solid var(--hairline)",
              borderRadius: "var(--radius-pill)",
              color: "var(--muted)",
            }}
          >
            <span>History</span>
            <kbd className="font-citation text-[10px]">⌘K</kbd>
          </button>
        )}

        <NotificationBell />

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
