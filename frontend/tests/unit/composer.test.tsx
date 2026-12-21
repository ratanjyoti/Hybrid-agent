import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { Composer, MAX_MESSAGE, withoutMention } from "@/components/session/composer";

const sessionFiles = vi.fn();
const projectFiles = vi.fn();

vi.mock("@/lib/api/hooks", () => ({
  useFileList: (id: string, enabled: boolean) => sessionFiles(id, enabled),
  useProjectFileList: (id: string, enabled: boolean) => projectFiles(id, enabled),
}));

const FILES = { data: { files: ["app/main.py", "app/models.py", "README.md"], truncated: false } };

// jsdom has no layout: a textarea's scrollHeight follows its text here (one line empty, over the 156 px cap when long).
beforeAll(() => {
  Object.defineProperty(HTMLTextAreaElement.prototype, "scrollHeight", {
    configurable: true,
    get(this: HTMLTextAreaElement) {
      return this.value.length > 1000 ? 600 : 40;
    },
  });
});
afterAll(() => {
  delete (HTMLTextAreaElement.prototype as { scrollHeight?: number }).scrollHeight;
});

function setup(props: Partial<Parameters<typeof Composer>[0]> = {}) {
  const onSubmit = vi.fn<(v: unknown) => Promise<void>>().mockResolvedValue(undefined);
  render(
    <Composer
      mode="build"
      policy="auto"
      onModeChange={() => undefined}
      onPolicyChange={() => undefined}
      onSubmit={onSubmit}
      {...props}
    />,
  );
  const box = screen.getByRole("textbox", { name: "Message" }) as HTMLTextAreaElement;
  const type = (value: string) => fireEvent.change(box, { target: { value, selectionStart: value.length } });
  return { box, type, onSubmit };
}

describe("Composer", () => {
  beforeEach(() => {
    sessionFiles.mockReset().mockReturnValue({ data: undefined });
    projectFiles.mockReset().mockReturnValue({ data: undefined });
  });
  afterEach(cleanup);

  it("gives each composer its own input id, so every one is labelled 'Message' once (ask-chat-06)", () => {
    const props = { mode: "ask", policy: "auto", onModeChange: vi.fn(), onPolicyChange: vi.fn(), onSubmit: vi.fn() } as const;
    render(
      <>
        <Composer {...props} placeholder="Home" />
        <Composer {...props} placeholder="Session" />
      </>,
    );
    const boxes = screen.getAllByRole("textbox", { name: "Message" });
    expect(boxes).toHaveLength(2);
    expect(boxes[0].id).not.toBe(boxes[1].id);
    expect(document.querySelectorAll("#composer-input")).toHaveLength(0);
    expect(boxes.every((b) => b.hasAttribute("data-composer"))).toBe(true);
  });

  it("shrinks back to one line after a long message is sent (ask-chat-02)", async () => {
    let release: (() => void) | undefined;
    const { box, type, onSubmit } = setup();
    onSubmit.mockImplementation(() => new Promise<void>((r) => (release = r)));
    type("y ".repeat(2500));
    expect(box.style.height).toBe("156px");

    fireEvent.keyDown(box, { key: "Enter" });
    await act(async () => release?.());
    expect(onSubmit).toHaveBeenCalledTimes(1);
    expect(box.value).toBe("");
    expect(box.style.height).toBe("40px");
  });

  it("counts near the 20,000 limit and will not send above it (ask-chat-04)", () => {
    const { box, type, onSubmit } = setup();
    const send = screen.getByRole("button", { name: "Send" });

    type("a".repeat(17_999));
    expect(screen.queryByText(/\/ 20,000/)).toBeNull();

    type("a".repeat(18_500));
    expect(screen.getByText(/18,500 \/ 20,000/)).toBeInTheDocument();
    expect(box).toHaveAccessibleDescription("18,500 of 20,000 characters");
    expect(send).toBeEnabled();
    expect(box).not.toHaveAttribute("aria-invalid");

    type("a".repeat(MAX_MESSAGE));
    expect(send).toBeEnabled(); // exactly the limit is allowed

    type("a".repeat(MAX_MESSAGE + 1));
    expect(screen.getByText(/20,001 \/ 20,000/)).toHaveTextContent("20,001 / 20,000 · too long");
    expect(box).toHaveAttribute("aria-invalid", "true");
    expect(box).toHaveAccessibleDescription("20,001 of 20,000 characters: too long to send");
    expect(send).toBeDisabled();
    fireEvent.keyDown(box, { key: "Enter" });
    expect(onSubmit).not.toHaveBeenCalled();

    // Spaces around the text are not sent, and an emoji is one character to the server (Python's len).
    type(` ${"😀".repeat(MAX_MESSAGE)}  `);
    expect(send).toBeEnabled();
  });

  it("offers the project's files on @ without a session (Home, ask-chat-03), and none without a project", () => {
    projectFiles.mockReturnValue(FILES);
    const { type } = setup({ projectId: "p1" });
    expect(projectFiles).toHaveBeenLastCalledWith("p1", true);
    expect(sessionFiles).toHaveBeenLastCalledWith("", false);
    type("Look at @main");
    expect(screen.getByRole("listbox", { name: "Files" })).toHaveTextContent("app/main.py");
    cleanup();

    const chat = setup();
    expect(projectFiles).toHaveBeenLastCalledWith("", false);
    chat.type("Look at @main");
    expect(screen.queryByRole("listbox", { name: "Files" })).toBeNull();
  });

  it("uses the session's files in a session, not the project's", () => {
    sessionFiles.mockReturnValue(FILES);
    const { type } = setup({ sessionId: "s1", projectId: "p1" });
    expect(sessionFiles).toHaveBeenLastCalledWith("s1", true);
    expect(projectFiles).toHaveBeenLastCalledWith("p1", false);
    type("@models");
    expect(screen.getByRole("listbox", { name: "Files" })).toHaveTextContent("app/models.py");
  });

  it("shows a chosen file as a removable @path chip and sends it as a mention (ask-chat-08)", async () => {
    sessionFiles.mockReturnValue(FILES);
    const { box, type, onSubmit } = setup({ sessionId: "s1" });
    type("Look at @main");
    fireEvent.keyDown(box, { key: "Enter" }); // picks the first file
    expect(box.value).toBe("Look at @app/main.py ");
    const chips = screen.getByRole("list", { name: "Mentioned files" });
    expect(chips).toHaveTextContent("@app/main.py");

    fireEvent.click(screen.getByRole("button", { name: "Remove @app/main.py" }));
    expect(box.value).toBe("Look at ");
    expect(screen.queryByRole("list", { name: "Mentioned files" })).toBeNull();

    type("Compare @README.md and @app/models.py, then @nope.txt");
    expect(screen.getByRole("list", { name: "Mentioned files" }).querySelectorAll("li")).toHaveLength(2);
    fireEvent.keyDown(box, { key: "Enter" });
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    expect(onSubmit.mock.calls[0][0]).toMatchObject({ mentions: ["README.md", "app/models.py"] });
  });
});

describe("withoutMention", () => {
  it("removes the @path and the space after it, and keeps everything else", () => {
    expect(withoutMention("Look at @a.py and @b.py", "a.py")).toBe("Look at and @b.py");
    expect(withoutMention("@a.py", "a.py")).toBe("");
    expect(withoutMention("Fix @a.py, then test", "a.py")).toBe("Fix , then test");
    expect(withoutMention("Fix @a.py\nnext", "a.py")).toBe("Fix \nnext");
    expect(withoutMention("Keep @a.pyc and x@a.py", "a.py")).toBe("Keep @a.pyc and x@a.py");
    expect(withoutMention("Both @src/a+b.ts @src/a+b.ts", "src/a+b.ts")).toBe("Both ");
  });
});
