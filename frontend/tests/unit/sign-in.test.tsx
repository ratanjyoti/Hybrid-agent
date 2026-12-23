import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { SignIn } from "@/components/shell/sign-in";
import { ApiError } from "@/lib/api/client";

const { replace, login, signUp } = vi.hoisted(() => ({ replace: vi.fn(), login: vi.fn(), signUp: vi.fn() }));
let next: string | null = null;
let open: boolean | undefined = true;
let freeGemini = false;
let claude = false;
let keptDays = 0;

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace }),
  useSearchParams: () => ({ get: () => next }),
}));
vi.mock("@/components/shell/sidebar", () => ({ APP_NAME: "Coding Agent" }));
vi.mock("@/lib/api/hooks", () => ({
  useMe: () => ({ data: undefined }),
  useLogin: () => ({ mutateAsync: login, isPending: false }),
  useSignUp: () => ({ mutateAsync: signUp, isPending: false }),
  useServiceStatus: () => ({
    isSuccess: open !== undefined,
    data:
      open === undefined
        ? undefined
        : {
            signup_enabled: open,
            worker_online: true,
            gemini_free_tier: freeGemini,
            claude_models: claude,
            files_kept_days: keptDays,
          },
  }),
}));

vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} }); // Radix's checkbox uses it

const fill = (email: string, password: string) => {
  fireEvent.change(screen.getByLabelText("Email"), { target: { value: email } });
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: password } });
};
const press = (name: string) => act(async () => void fireEvent.click(screen.getByRole("button", { name })));

describe("Sign up (ADR 0047)", () => {
  beforeEach(() => {
    next = null;
    open = true;
    freeGemini = false;
    claude = false;
    keptDays = 0;
    for (const fn of [replace, login, signUp]) fn.mockReset();
  });
  afterEach(cleanup);

  it("says when unused files can be deleted", () => {
    const { rerender } = render(<SignIn signUp />);
    expect(screen.queryByText(/can be deleted/)).toBeNull();
    keptDays = 7;
    rerender(<SignIn signUp />);
    expect(screen.getByText(/do not use for 7 days can be deleted/)).toBeInTheDocument();
  });

  it("the sign-in page links to it only when it is on, and keeps where the person was going", () => {
    next = "/s/abc";
    const { rerender } = render(<SignIn />);
    expect(screen.getByRole("link", { name: "Create an account" })).toHaveAttribute("href", "/sign-up?next=%2Fs%2Fabc");
    for (const state of [false, undefined]) {
      open = state;
      rerender(<SignIn />);
      expect(screen.queryByRole("link", { name: "Create an account" })).toBeNull();
    }
  });

  it("creates the account and goes on", async () => {
    signUp.mockResolvedValue({});
    next = "/projects";
    render(<SignIn signUp />);
    fill(" ann@example.com ", "a long password");
    await press("Create account");
    expect(signUp).toHaveBeenCalledWith({ email: "ann@example.com", password: "a long password", confirmed: false });
    expect(login).not.toHaveBeenCalled();
    expect(replace).toHaveBeenCalledWith("/projects");
  });

  it("checks the password length and shows the server's reason", async () => {
    render(<SignIn signUp />);
    fill("ann@example.com", "short");
    await press("Create account");
    expect(signUp).not.toHaveBeenCalled();
    expect(screen.getByRole("alert")).toHaveTextContent("at least 10 characters");
    signUp.mockRejectedValue(new ApiError(409, "email_taken", "There is already an account with this email. Sign in."));
    fill("ann@example.com", "a long password");
    await press("Create account");
    expect(screen.getByRole("alert")).toHaveTextContent("There is already an account with this email");
    expect(replace).not.toHaveBeenCalled();
  });

  it("asks for a confirmation when the agent runs on Google's free service", async () => {
    freeGemini = true;
    signUp.mockResolvedValue({});
    render(<SignIn signUp />);
    expect(screen.getByText(/Google may use your messages and code/)).toBeInTheDocument();
    fill("ann@example.com", "a long password");
    await press("Create account");
    expect(signUp).not.toHaveBeenCalled();
    expect(screen.getByRole("alert")).toHaveTextContent("Tick the box");
    fireEvent.click(screen.getByRole("checkbox"));
    await press("Create account");
    expect(signUp).toHaveBeenCalledWith(expect.objectContaining({ confirmed: true }));
    cleanup();
    render(<SignIn />);
    expect(screen.queryByRole("checkbox")).toBeNull();
  });

  it("names Anthropic too when some steps go to Claude (ADR 0054)", () => {
    freeGemini = true;
    const { rerender } = render(<SignIn signUp />);
    expect(screen.queryByText(/Anthropic/)).toBeNull();
    claude = true;
    rerender(<SignIn signUp />);
    expect(screen.getByText(/Some steps, such as plans and reviews, go to Anthropic's Claude API/)).toBeInTheDocument();
  });

  it("says so when new accounts are not open", () => {
    open = false;
    render(<SignIn signUp />);
    expect(screen.getByText("New accounts are not open on this site.")).toBeInTheDocument();
    expect(screen.queryByLabelText("Password")).toBeNull();
    expect(screen.getByRole("link", { name: "Sign in" })).toHaveAttribute("href", "/sign-in");
  });

  it("signing in still gives one message for a wrong email or password", async () => {
    login.mockRejectedValue(new ApiError(401, "unauthorized", "whatever the server says"));
    render(<SignIn />);
    fill("ann@example.com", "x");
    await press("Sign in");
    expect(screen.getByRole("alert")).toHaveTextContent("Email or password is wrong.");
  });
});
