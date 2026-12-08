"use client";

/**
 * Monaco editor and diff editor, loaded only when a tab needs them (next/dynamic, ssr: false; plan 7.10).
 * The editor files are served by the app itself from /monaco/vs (copied from node_modules at build), never a CDN.
 */
import { DiffEditor, Editor, loader, type BeforeMount, type DiffOnMount } from "@monaco-editor/react";
import { useEffect, useRef } from "react";

import { useDark } from "@/lib/use-dark";

loader.config({ paths: { vs: "/monaco/vs" } });

/**
 * App themes: the app's surfaces, and diff highlights light enough that syntax colours keep 4.5:1 on them (the stock
 * vs-dark inserted-line green measured 2.6:1 under blue keywords with axe).
 */
const defineThemes: BeforeMount = (monaco) => {
  monaco.editor.defineTheme("ca-light", {
    base: "vs",
    inherit: true,
    rules: [],
    colors: {
      "editor.background": "#ffffff",
      "diffEditor.insertedTextBackground": "#2da44e1f",
      "diffEditor.insertedLineBackground": "#2da44e14",
      "diffEditor.removedTextBackground": "#cf222e1f",
      "diffEditor.removedLineBackground": "#cf222e14",
    },
  });
  monaco.editor.defineTheme("ca-dark", {
    base: "vs-dark",
    inherit: true,
    rules: [],
    colors: {
      "editor.background": "#1a191b",
      "diffEditor.insertedTextBackground": "#2ea0431a",
      "diffEditor.insertedLineBackground": "#2ea0430f",
      "diffEditor.removedTextBackground": "#f851491a",
      "diffEditor.removedLineBackground": "#f851490f",
    },
  });
};

const OPTIONS = {
  fontFamily: "var(--font-geist-mono), ui-monospace, monospace",
  fontSize: 13,
  lineHeight: 20,
  minimap: { enabled: false },
  scrollBeyondLastLine: false,
  renderLineHighlight: "none" as const,
  automaticLayout: true,
  padding: { top: 8 },
};

export function CodeEditor({
  value,
  language,
  readOnly,
  onChange,
  path,
}: {
  value: string;
  language: string;
  readOnly: boolean;
  onChange?: (v: string) => void;
  path: string;
}) {
  const dark = useDark();
  return (
    <Editor
      height="100%"
      path={path}
      value={value}
      language={language}
      theme={dark ? "ca-dark" : "ca-light"}
      beforeMount={defineThemes}
      onChange={(v) => onChange?.(v ?? "")}
      options={{ ...OPTIONS, readOnly, domReadOnly: readOnly, ariaLabel: `${path}${readOnly ? " (read only)" : ""}` }}
      loading={<div className="p-4 text-small text-text-muted">Loading the editor...</div>}
    />
  );
}

export function DiffView({
  original,
  modified,
  language,
  sideBySide,
  path,
}: {
  original: string;
  modified: string;
  language: string;
  sideBySide: boolean;
  path: string;
}) {
  const dark = useDark();
  // The wrapper disposes the models before the widget lets go of them ("TextModel got disposed before
  // DiffEditorWidget model got reset"). Keep them, then detach and dispose them here.
  const editorRef = useRef<Parameters<DiffOnMount>[0] | null>(null);
  useEffect(
    () => () => {
      const ed = editorRef.current;
      if (!ed) return;
      const model = ed.getModel();
      try {
        ed.setModel(null);
      } catch {
        /* already disposed */
      }
      model?.original.dispose();
      model?.modified.dispose();
    },
    [],
  );
  return (
    <DiffEditor
      onMount={(ed) => {
        editorRef.current = ed;
        // The inner editors do not take the diff-level labels in this Monaco version.
        ed.getOriginalEditor().updateOptions({ ariaLabel: `${path} before the session (read only)` });
        ed.getModifiedEditor().updateOptions({ ariaLabel: `${path} now (read only)` });
      }}
      keepCurrentOriginalModel
      keepCurrentModifiedModel
      height="100%"
      original={original}
      modified={modified}
      language={language}
      originalModelPath={`original/${path}`}
      modifiedModelPath={`modified/${path}`}
      theme={dark ? "ca-dark" : "ca-light"}
      beforeMount={defineThemes}
      options={{
        ...OPTIONS,
        readOnly: true,
        renderSideBySide: sideBySide,
        useInlineViewWhenSpaceIsLimited: true,
        originalEditable: false,
        ariaLabel: `Changes in ${path}`,
        originalAriaLabel: `${path} before the session`,
        modifiedAriaLabel: `${path} now`,
      }}
      loading={<div className="p-4 text-small text-text-muted">Loading the diff...</div>}
    />
  );
}
