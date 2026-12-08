export type ThemePreference = "light" | "dark" | "system";

export const THEME_STORAGE_KEY = "ca-theme";

/** Inline script run before first paint: applies the saved or system theme to <html>. */
export const THEME_SCRIPT = `(function(){try{var p=localStorage.getItem("${THEME_STORAGE_KEY}")||"system";var d=p==="dark"||(p==="system"&&window.matchMedia("(prefers-color-scheme: dark)").matches);var c=document.documentElement.classList;c.toggle("dark",d);c.toggle("light",!d);}catch(e){}})();`;

export function readThemePreference(): ThemePreference {
  if (typeof window === "undefined") return "system";
  const v = window.localStorage.getItem(THEME_STORAGE_KEY);
  return v === "light" || v === "dark" ? v : "system";
}

export function resolveDark(pref: ThemePreference): boolean {
  if (pref === "system") return window.matchMedia("(prefers-color-scheme: dark)").matches;
  return pref === "dark";
}

export function applyTheme(pref: ThemePreference): void {
  window.localStorage.setItem(THEME_STORAGE_KEY, pref);
  const dark = resolveDark(pref);
  document.documentElement.classList.toggle("dark", dark);
  document.documentElement.classList.toggle("light", !dark);
}
