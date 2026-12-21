"use client";

/** UI state (plan 7.10): sidebar, right panel width and tab, Home's project, composer defaults. Saved in localStorage. */
import { create } from "zustand";
import { createJSONStorage, persist } from "zustand/middleware";

import type { Mode, Policy } from "@/lib/api/hooks";

export type PanelTab = "changes" | "files" | "terminal" | "tasks";
export const PANEL_TABS: PanelTab[] = ["changes", "files", "terminal", "tasks"];

interface UiState {
  sidebarCollapsed: boolean;
  mobileNavOpen: boolean;
  panelOpen: boolean;
  panelSize: number;
  panelTab: PanelTab;
  /**
   * The project Home should start with, once (ADR 0038): set by "Open" on the Projects page, a new project or /clear,
   * and taken by Home when it opens. Otherwise Home starts with no project.
   */
  homeProject: string | null;
  /**
   * Settings' default mode and model policy, changed only there. A composer starts from them; a choice made in a
   * composer stays in that composer (Home) or its session and does not overwrite them.
   */
  mode: Mode;
  policy: Policy;
  paletteOpen: boolean;
  shortcutsOpen: boolean;
  /** A file the Changes or Files tab should select when it opens ("Open in Changes"). */
  focusPath: string | null;
  toggleSidebar: () => void;
  setMobileNav: (open: boolean) => void;
  setPanelOpen: (open: boolean) => void;
  togglePanel: () => void;
  setPanelSize: (size: number) => void;
  openTab: (tab: PanelTab, path?: string | null) => void;
  setHomeProject: (id: string | null) => void;
  setMode: (mode: Mode) => void;
  setPolicy: (policy: Policy) => void;
  setPalette: (open: boolean) => void;
  setShortcuts: (open: boolean) => void;
  clearFocusPath: () => void;
}

export const useUi = create<UiState>()(
  persist(
    (set) => ({
      sidebarCollapsed: false,
      mobileNavOpen: false,
      panelOpen: false,
      panelSize: 45,
      panelTab: "changes",
      homeProject: null,
      mode: "build",
      policy: "auto",
      paletteOpen: false,
      shortcutsOpen: false,
      focusPath: null,
      toggleSidebar: () => set((s) => ({ sidebarCollapsed: !s.sidebarCollapsed })),
      setMobileNav: (open) => set({ mobileNavOpen: open }),
      setPanelOpen: (open) => set({ panelOpen: open }),
      togglePanel: () => set((s) => ({ panelOpen: !s.panelOpen })),
      setPanelSize: (size) => set({ panelSize: Math.round(Math.min(70, Math.max(25, size))) }),
      openTab: (tab, path = null) => set({ panelOpen: true, panelTab: tab, focusPath: path }),
      setHomeProject: (id) => set({ homeProject: id }),
      setMode: (mode) => set({ mode }),
      setPolicy: (policy) => set({ policy }),
      setPalette: (open) => set({ paletteOpen: open }),
      setShortcuts: (open) => set({ shortcutsOpen: open }),
      clearFocusPath: () => set({ focusPath: null }),
    }),
    {
      name: "ca-ui",
      storage: createJSONStorage(() => localStorage),
      partialize: (s) => ({
        sidebarCollapsed: s.sidebarCollapsed,
        panelOpen: s.panelOpen,
        panelSize: s.panelSize,
        panelTab: s.panelTab,
        homeProject: s.homeProject,
        mode: s.mode,
        policy: s.policy,
      }),
      skipHydration: true,
    },
  ),
);
