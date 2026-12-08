"use client";

import { Monitor, Moon, Sun } from "lucide-react";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { applyTheme, readThemePreference, type ThemePreference } from "@/lib/theme";

const NEXT: Record<ThemePreference, ThemePreference> = { system: "light", light: "dark", dark: "system" };
const LABEL: Record<ThemePreference, string> = { system: "System theme", light: "Light theme", dark: "Dark theme" };

export function ThemeToggle({ compact = false }: { compact?: boolean }) {
  const [pref, setPref] = useState<ThemePreference>("system");

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- read the stored preference once after mount
    setPref(readThemePreference());
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    const onChange = () => {
      if (readThemePreference() === "system") applyTheme("system");
    };
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, []);

  const Icon = pref === "light" ? Sun : pref === "dark" ? Moon : Monitor;
  const next = NEXT[pref];
  return (
    <Button
      variant="ghost"
      size={compact ? "icon" : "sm"}
      aria-label={`${LABEL[pref]}. Switch to ${LABEL[next].toLowerCase()}`}
      title={`${LABEL[pref]} (click for ${LABEL[next].toLowerCase()})`}
      onClick={() => {
        applyTheme(next);
        setPref(next);
      }}
      className={compact ? "" : "justify-start gap-2"}
    >
      <Icon className="size-4" aria-hidden />
      {!compact && <span>{LABEL[pref]}</span>}
    </Button>
  );
}
