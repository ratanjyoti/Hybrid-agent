import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { Markdown } from "@/components/session/markdown";

vi.mock("shiki", () => ({
  bundledLanguages: { ts: {} },
  codeToHtml: async (code: string) => `<pre data-testid="hl">${code}</pre>`,
}));

const block = (code: string) => "```ts\n" + code + "\n```";

describe("Markdown code blocks", () => {
  afterEach(cleanup);

  it("never shows an older highlight for newer code (streaming), and uses the cache at once", async () => {
    const { container, rerender } = render(<Markdown text={block("const a = 1")} />);
    await waitFor(() => expect(screen.getByTestId("hl")).toHaveTextContent("const a = 1"));

    // More code streamed in: plain text of the new code until its highlight is ready, not the old prefix.
    rerender(<Markdown text={block("const a = 1 + 2")} />);
    expect(screen.queryByTestId("hl")).toBeNull();
    expect(container).toHaveTextContent("const a = 1 + 2");
    await waitFor(() => expect(screen.getByTestId("hl")).toHaveTextContent("const a = 1 + 2"));

    // Code that was highlighted before comes from the cache straight away.
    rerender(<Markdown text={block("const a = 1")} />);
    expect(screen.getByTestId("hl")).toHaveTextContent(/^const a = 1$/);
  });
});
