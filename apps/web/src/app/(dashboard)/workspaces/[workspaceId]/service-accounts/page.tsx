import type { Metadata } from "next";
import Link from "next/link";

import { ActionForm } from "@/components/action-form";
import { ScopeFields } from "@/components/scope-fields";
import { Badge, Card, Input, Label } from "@/components/ui";
import { api, expectAllowed } from "@/lib/api";
import { cursor } from "@/lib/validate";

import { workspace } from "../workspace";
import { createServiceAccount } from "./actions";
import { AdminsOnly } from "./admins-only";

export const metadata: Metadata = { title: "Service accounts" };

export default async function ServiceAccounts({
  params,
  searchParams,
}: {
  params: Promise<{ workspaceId: string }>;
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const current = await workspace((await params).workspaceId);
  const after = cursor((await searchParams).after);
  const page = await expectAllowed(
    await (await api()).GET("/v1/workspaces/{workspace_id}/service-accounts", {
      params: { path: { workspace_id: current.id }, query: { limit: 50, after } },
    }),
  );
  if (!page) {
    return <AdminsOnly />;
  }
  const base = `/workspaces/${current.id}/service-accounts`;
  return (
    <div className="grid gap-6">
      <Card>
        <p className="mb-4 text-sm text-zinc-600">
          Service accounts let applications and agents call the API for this workspace
          only, with scoped, expiring, revocable keys.
        </p>
        {page.items.length === 0 ? (
          <p className="text-sm text-zinc-600">No service accounts yet.</p>
        ) : (
          <ul className="divide-y divide-zinc-100">
            {page.items.map((item) => (
              <li key={item.id} className="flex items-center justify-between gap-4 py-3">
                <Link href={`${base}/${item.id}`} className="font-medium hover:underline">
                  {item.name}
                </Link>
                <span className="flex gap-2">
                  <Badge>{item.allowed_scopes.length} scopes</Badge>
                  {item.status !== "active" ? <Badge>{item.status}</Badge> : null}
                </span>
              </li>
            ))}
          </ul>
        )}
        {after || page.next_cursor ? (
          <nav className="mt-4 flex gap-4 text-sm">
            {after ? <Link href={base} className="underline">First page</Link> : null}
            {page.next_cursor ? (
              <Link href={`${base}?after=${page.next_cursor}`} className="underline">
                Next page
              </Link>
            ) : null}
          </nav>
        ) : null}
      </Card>
      <Card title="Create a service account">
        <ActionForm
          action={createServiceAccount}
          submit="Create service account"
          pending="Creating…"
          className="grid gap-4"
        >
          <input type="hidden" name="workspace_id" value={current.id} />
          <div className="grid gap-3 sm:grid-cols-2">
            <Label>
              Name
              <Input name="name" required maxLength={120} />
            </Label>
            <Label>
              Description
              <Input name="description" maxLength={1000} />
            </Label>
          </div>
          <ScopeFields
            name="allowed_scopes"
            legend="Scope ceiling: the most any of its keys can do"
            checked={["workspace:read", "knowledge_bases:read", "retrieval:query"]}
          />
        </ActionForm>
      </Card>
    </div>
  );
}
