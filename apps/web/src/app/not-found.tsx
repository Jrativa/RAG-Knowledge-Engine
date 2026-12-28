import Link from "next/link";

export default function NotFound() {
  return (
    <main className="mx-auto mt-24 max-w-md text-center">
      <h1 className="text-xl font-semibold">Not found</h1>
      <p className="mt-2 text-sm text-zinc-600">
        It does not exist, or your account cannot access it.
      </p>
      <Link href="/workspaces" className="mt-4 inline-block text-sm underline">
        Back to workspaces
      </Link>
    </main>
  );
}
