import { useEffect, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router";
import { IconBook, IconHome, IconSprout, IconUser } from "./Icons";
import { withViewTransition } from "./theme";

export function BottomNav() {
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const [compact, setCompact] = useState(false);
  const [hovered, setHovered] = useState(false);
  const [focused, setFocused] = useState(false);
  const lastScrollY = useRef(0);

  const go = (to: string) => withViewTransition(() => navigate(to));

  useEffect(() => {
    setCompact(false);
    lastScrollY.current = window.scrollY;
  }, [pathname]);

  useEffect(() => {
    let ticking = false;

    const updateOnScroll = () => {
      const y = window.scrollY;
      const nearTop = y < 48;
      const nearBottom =
        window.innerHeight + y >= document.documentElement.scrollHeight - 48;

      if (nearTop || nearBottom) {
        setCompact(false);
      } else if (y > lastScrollY.current + 8) {
        setCompact(true);
      } else if (y < lastScrollY.current - 8) {
        setCompact(false);
      }

      lastScrollY.current = y;
      ticking = false;
    };

    const onScroll = () => {
      if (!ticking) {
        ticking = true;
        window.requestAnimationFrame(updateOnScroll);
      }
    };

    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, []);

  const isExpanded = !compact || hovered || focused;

  const items = [
    { path: "/", label: "Home", Icon: IconHome },
    { path: "/investigate", label: "Investigate", Icon: IconSprout },
    { path: "/report", label: "Report", Icon: IconBook },
    { path: "/sources", label: "Sources", Icon: IconUser },
  ];

  return (
    <nav
      aria-label="Bottom navigation"
      onMouseEnter={() => setHovered(true)}
      onMouseLeave={() => setHovered(false)}
      onFocus={() => setFocused(true)}
      onBlur={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget)) {
          setFocused(false);
        }
      }}
      className={`bottom-dock fixed left-1/2 -translate-x-1/2 z-20 flex items-center transition-all duration-300 ease-out ${
        isExpanded
          ? "bottom-4 sm:bottom-5 px-3.5 py-2 gap-2.5 sm:gap-4 opacity-100 scale-100"
          : "bottom-2.5 px-2.5 py-1.5 gap-1.5 sm:gap-2 opacity-80 hover:opacity-100 scale-[0.94]"
      }`}
      style={{
        backgroundColor: "color-mix(in srgb, var(--surface) 86%, transparent)",
        backdropFilter: "blur(14px)",
        WebkitBackdropFilter: "blur(14px)",
        border: "1px solid var(--hairline)",
        borderRadius: "var(--radius-dock)",
        boxShadow: isExpanded
          ? "0 12px 32px rgba(10, 14, 10, 0.35)"
          : "0 6px 18px rgba(10, 14, 10, 0.22)",
      }}
    >
      {items.map(({ path, label, Icon }) => {
        const active = pathname === path;
        return (
          <button
            key={path}
            type="button"
            title={label}
            onClick={() => go(path)}
            aria-current={active ? "page" : undefined}
            className={`flex items-center justify-center bg-transparent border-0 cursor-pointer transition-all duration-200 ${
              isExpanded
                ? "flex-col gap-1 px-2.5 sm:px-3 py-1.5 min-w-[54px] sm:min-w-[60px] min-h-[44px]"
                : "flex-row gap-1.5 px-2 py-1 min-w-[38px] min-h-[36px]"
            }`}
            style={{ color: active ? "var(--ink)" : "var(--muted)" }}
          >
            <span
              className={`rounded-full flex items-center justify-center transition-all duration-200 ${
                isExpanded ? "w-9 h-9" : "w-7 h-7"
              }`}
              style={{
                backgroundColor: active ? "var(--surface-badge)" : "transparent",
                color: active ? "var(--sage-mint)" : "var(--muted)",
              }}
            >
              <Icon width={isExpanded ? 18 : 16} height={isExpanded ? 18 : 16} />
            </span>
            {(isExpanded || active) && (
              <span
                className={`text-[11px] leading-none whitespace-nowrap transition-opacity duration-200 ${
                  !isExpanded && active ? "font-medium pr-1" : ""
                }`}
              >
                {label}
              </span>
            )}
          </button>
        );
      })}
    </nav>
  );
}
