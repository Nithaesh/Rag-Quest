import { useEffect, useState } from "react";

export type ThemeMode = "dark" | "slate" | "light";

const STORAGE_KEY = "mwi_theme";
const THEME_ORDER: ThemeMode[] = ["dark", "slate", "light"];

export const THEME_LABELS: Record<ThemeMode, string> = {
  dark: "Sage",
  slate: "Archive",
  light: "Paper",
};

export function getInitialTheme(): ThemeMode {
  if (typeof window === "undefined") return "dark";
  const stored = window.localStorage.getItem(STORAGE_KEY);
  if (stored === "light" || stored === "dark" || stored === "slate") return stored;
  return "dark";
}

export function applyTheme(mode: ThemeMode): void {
  if (typeof document === "undefined") return;
  document.documentElement.setAttribute("data-theme", mode);
  window.localStorage.setItem(STORAGE_KEY, mode);
}

export function useTheme(): [ThemeMode, () => void] {
  const [theme, setTheme] = useState<ThemeMode>(getInitialTheme);

  useEffect(() => {
    applyTheme(theme);
  }, [theme]);

  const toggle = () =>
    setTheme((prev) => {
      const idx = THEME_ORDER.indexOf(prev);
      return THEME_ORDER[(idx + 1) % THEME_ORDER.length];
    });
  return [theme, toggle];
}

export function withViewTransition(callback: () => void): void {
  if (typeof document === "undefined") {
    callback();
    return;
  }
  const prefersReduced =
    typeof window !== "undefined" &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const doc = document as Document & {
    startViewTransition?: (cb: () => void) => { finished?: Promise<void> };
  };
  if (!prefersReduced && typeof doc.startViewTransition === "function") {
    try {
      const transition = doc.startViewTransition(callback);
      transition?.finished?.catch(() => undefined);
    } catch {
      callback();
    }
  } else {
    callback();
  }
}
