import type { Metadata } from "next";
import { Suspense } from "react";

import { SignIn } from "@/components/shell/sign-in";

export const metadata: Metadata = { title: "Create your account" };

export default function Page() {
  return (
    <Suspense>
      <SignIn signUp />
    </Suspense>
  );
}
