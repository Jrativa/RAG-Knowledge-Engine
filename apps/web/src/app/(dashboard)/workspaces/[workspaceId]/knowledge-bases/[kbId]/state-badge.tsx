const TONES: Record<string, string> = {
  ready: "bg-emerald-50 text-emerald-800",
  succeeded: "bg-emerald-50 text-emerald-800",
  failed: "bg-red-50 text-red-800",
  cancelled: "bg-zinc-100 text-zinc-700",
};

/** A document or job state, coloured by outcome. */
export function StateBadge({ state }: { state: string }) {
  return (
    <span
      className={
        "rounded-full px-2 py-0.5 text-xs font-medium " +
        (TONES[state] ?? "bg-amber-50 text-amber-800")
      }
    >
      {state}
    </span>
  );
}
