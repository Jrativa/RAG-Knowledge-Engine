"use client";

import { Button } from "@/components/ui";

export default function DashboardError({ reset }: { error: Error; reset: () => void }) {
  return (
    <div role="alert" className="rounded-lg border border-red-200 bg-white p-6">
      <h2 className="font-semibold">Something went wrong</h2>
      <p className="mt-1 text-sm text-zinc-600">
        The Knowledge Engine API could not complete the request.
      </p>
      <Button className="mt-4" variant="secondary" onClick={reset}>
        Try again
      </Button>
    </div>
  );
}
