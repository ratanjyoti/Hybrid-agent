// @vitest-environment node
import { readFileSync } from "node:fs";

import { mauve, mauveDark } from "@radix-ui/colors";
import { codeToHtml } from "shiki";
import { describe, expect, it } from "vitest";

import { CODE_THEMES } from "@/components/session/markdown";

const channels = (hex: string) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255);

/** WCAG 2 contrast ratio of a #rrggbb or #rrggbbaa colour on a #rrggbb background (alpha blended over it). */
function contrast(fg: string, bg: string): number {
  const alpha = fg.length === 9 ? parseInt(fg.slice(7), 16) / 255 : 1;
  const back = channels(bg);
  const front = channels(fg).map((c, i) => alpha * c + (1 - alpha) * back[i]);
  const lum = (rgb: number[]) => {
    const [r, g, b] = rgb.map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const [hi, lo] = [lum(front), lum(back)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

// Keywords, operators, strings, numbers, comments, decorators, tags and attributes in the languages replies use most.
const SAMPLES: Record<string, string> = {
  python: '# comment\n@decorator\ndef f(x: int = 1) -> str:\n    """doc"""\n    if x > 0 and x != 2:\n        return f"{x!r}\\n"\n    raise ValueError("bad")\n',
  ts: '// comment\nimport { a } from "b";\nexport const x: number = 1 + 2;\nfunction f<T>(y: T): T { return y ?? null; }\nconst t = `a${x}`;\n',
  tsx: 'export const A = () => <div className="x">{1}</div>;',
  bash: '#!/bin/bash\n# comment\nexport A="b" && echo $A | grep -E "x" > /dev/null\n',
  json: '{"a": 1, "b": [true, null, "s"]}',
  yaml: "a: 1\nb: [x, 'y']\n# comment\n",
  diff: "--- a\n+++ b\n@@ -1 +1 @@\n-old\n+new\n",
  css: ".a > b:hover { color: #fff; margin: 0 1px !important; }",
  html: '<!-- comment --><a href="x" class="y">t &amp;</a>',
  go: 'package main\n// comment\nfunc main() { fmt.Println("x", 1) }',
  rust: 'fn main() { let x: i32 = 1; println!("{}", x); } // comment',
  sql: "SELECT a, COUNT(*) FROM t WHERE b = 'x' -- comment",
};

describe("code block colours (ask-chat-05)", () => {
  it("sit on surface-2, which is mauve 2 in light and mauve 3 in dark", () => {
    const tokens = readFileSync(new URL("../../src/styles/tokens.css", import.meta.url), "utf8");
    expect(tokens).toMatch(/:root\s*{[^}]*--surface-2:\s*var\(--mauve-2\)/);
    expect(tokens).toMatch(/\.dark\s*{[^}]*--surface-2:\s*var\(--mauve-3\)/);
  });

  it("reach 4.5:1 for every token, comments included, in both themes", { timeout: 60_000 }, async () => {
    const failures: string[] = [];
    for (const [lang, code] of Object.entries(SAMPLES)) {
      const html = await codeToHtml(code, { lang, themes: CODE_THEMES, defaultColor: false });
      for (const [side, bg] of [
        ["light", mauve.mauve2],
        ["dark", mauveDark.mauve3],
      ] as const) {
        for (const m of html.matchAll(new RegExp(`--shiki-${side}:(#[0-9a-fA-F]{8}|#[0-9a-fA-F]{6})\\b`, "g"))) {
          const ratio = contrast(m[1], bg);
          if (ratio < 4.5) failures.push(`${lang} ${side} ${m[1]} ${ratio.toFixed(2)}`);
        }
      }
    }
    expect(failures).toEqual([]);
  });
});
