import { useLocation, useNavigate } from "react-router";
import { IconBook, IconHome, IconSprout, IconUser } from "./Icons";
import { withViewTransition } from "./theme";

export function BottomNav() {
  const { pathname } = useLocation();
  const navigate = useNavigate();

  const go = (to: string) => withViewTransition(() => navigate(to));

  const items = [
    { path: "/", label: "Home", Icon: IconHome },
    { path: "/investigate", label: "Investigate", Icon: IconSprout },
    { path: "/report", label: "Report", Icon: IconBook },
    { path: "/sources", label: "Sources", Icon: IconUser },
  ];

  return (
    <nav
      aria-label="Bottom navigation"
      className="bottom-dock fixed bottom-5 left-1/2 -translate-x-1/2 z-20 px-4 py-2 flex items-center gap-3 sm:gap-5"
      style={{
        backgroundColor: "var(--surface)",
        border: "1px solid var(--hairline)",
        borderRadius: "var(--radius-dock)",
        boxShadow: "0 12px 32px rgba(10, 14, 10, 0.35)",
      }}
    >
      {items.map(({ path, label, Icon }) => {
        const active = pathname === path;
        return (
          <button
            key={path}
            type="button"
            onClick={() => go(path)}
            aria-current={active ? "page" : undefined}
            className="flex flex-col items-center justify-center gap-1 px-3 py-1.5 bg-transparent border-0 cursor-pointer min-w-[60px] min-h-[44px]"
            style={{ color: active ? "var(--ink)" : "var(--muted)" }}
          >
            <span
              className="w-9 h-9 rounded-full flex items-center justify-center transition-colors duration-150"
              style={{
                backgroundColor: active ? "var(--surface-badge)" : "transparent",
                color: active ? "var(--sage-mint)" : "var(--muted)",
              }}
            >
              <Icon width={18} height={18} />
            </span>
            <span className="text-[11px] leading-none">{label}</span>
          </button>
        );
      })}
    </nav>
  );
}
