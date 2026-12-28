import type { Metadata } from "next";

import { safeReturnTo } from "@/lib/return-to";

export const metadata: Metadata = { title: "Sign in" };

const ERRORS: Record<string, string> = {
  denied: "Sign-in was cancelled or denied by the identity provider.",
  failed: "Sign-in could not be completed. Try again.",
  unavailable: "The identity provider is unavailable. Try again shortly.",
  token_too_large: "The identity provider issued a token too large for a session.",
};

export default async function SignIn({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const params = await searchParams;
  const error = typeof params.error === "string" ? ERRORS[params.error] : undefined;
  const returnTo = safeReturnTo(
    typeof params.returnTo === "string" ? params.returnTo : null,
  );
  return (
    <main className="mx-auto mt-24 max-w-sm rounded-lg border border-zinc-200 bg-white p-8 shadow-sm">
      <h1 className="text-xl font-semibold">Knowledge Engine</h1>
      <p className="mt-2 text-sm text-zinc-600">
        Sign in with your organization&apos;s identity provider to manage
        workspaces and knowledge bases.
      </p>
      {error ? (
        <p role="alert" className="mt-4 text-sm text-red-700">
          {error}
        </p>
      ) : null}
      {params.signedOut ? (
        <p role="status" className="mt-4 text-sm text-zinc-700">
          You are signed out.
        </p>
      ) : null}
      {/* A plain link: the route handler sets a cookie and redirects. */}
      <a
        href={`/auth/login?returnTo=${encodeURIComponent(returnTo)}`}
        className="mt-6 block rounded-md bg-zinc-900 px-3 py-2 text-center text-sm font-medium text-white hover:bg-zinc-700"
      >
        Sign in
      </a>
    </main>
  );
}
