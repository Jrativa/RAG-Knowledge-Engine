import { Card } from "@/components/ui";

/** Shown when the API refuses account management to a non-admin. */
export function AdminsOnly() {
  return (
    <Card>
      <p className="text-sm text-zinc-600">
        Only workspace owners and admins can manage service accounts and API keys.
      </p>
    </Card>
  );
}
