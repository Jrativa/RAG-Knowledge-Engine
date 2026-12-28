import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";

import { ActionForm } from "@/components/action-form";
import { ScopeFields } from "@/components/scope-fields";
import { Badge, Card, formatDate, Input, Label, Mono, Select } from "@/components/ui";
import { api, expectAllowed } from "@/lib/api";
import { cursor } from "@/lib/validate";

import { workspace } from "../../workspace";
import { issueKey, revokeKey, updateServiceAccount } from "../actions";
import { AdminsOnly } from "../admins-only";

export const metadata: Metadata = { title: "Service account" };

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** A key's state at request time. */
function keyState(key: { expires_at: string; revoked_at: string | null }) {
  if (key.revoked_at) return "revoked";
  return Date.parse(key.expires_at) <= Date.now() ? "expired" : "active";
}

export default async function ServiceAccount({
  params,
  searchParams,
}: {
  params: Promise<{ workspaceId: string; accountId: string }>;
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { workspaceId, accountId } = await params;
  if (!UUID.test(accountId)) {
    notFound();
  }
  const current = await workspace(workspaceId);
  const after = cursor((await searchParams).after);
  const path = { workspace_id: current.id, service_account_id: accountId };
  const client = await api();
  const serviceAccount = await expectAllowed(
    await client.GET("/v1/workspaces/{workspace_id}/service-accounts/{service_account_id}", {
      params: { path },
    }),
  );
  if (!serviceAccount) {
    return <AdminsOnly />;
  }
  const keys = await expectAllowed(
    await client.GET(
      "/v1/workspaces/{workspace_id}/service-accounts/{service_account_id}/api-keys",
      { params: { path, query: { limit: 50, after } } },
    ),
  );
  if (!keys) {
    return <AdminsOnly />;
  }
  const base = `/workspaces/${current.id}/service-accounts/${serviceAccount.id}`;
  const scope = (
    <>
      <input type="hidden" name="workspace_id" value={current.id} />
      <input type="hidden" name="service_account_id" value={serviceAccount.id} />
    </>
  );
  return (
    <div className="grid gap-6">
      <nav className="text-sm text-zinc-600">
        <Link href={`/workspaces/${current.id}/service-accounts`} className="hover:underline">
          Service accounts
        </Link>{" "}
        / <span className="font-medium text-zinc-900">{serviceAccount.name}</span>
      </nav>

      <Card title="Account">
        <ActionForm action={updateServiceAccount} submit="Save account" className="grid gap-4">
          {scope}
          <div className="grid gap-3 sm:grid-cols-3">
            <Label>
              Name
              <Input name="name" required maxLength={120} defaultValue={serviceAccount.name} />
            </Label>
            <Label>
              Description
              <Input name="description" maxLength={1000} defaultValue={serviceAccount.description ?? ""} />
            </Label>
            <Label>
              Status
              <Select name="status" defaultValue={serviceAccount.status}>
                <option value="active">Active</option>
                <option value="suspended">Suspended (pauses every key)</option>
              </Select>
            </Label>
          </div>
          <ScopeFields
            name="allowed_scopes"
            legend="Scope ceiling. Removing a scope takes it from existing keys immediately."
            checked={serviceAccount.allowed_scopes}
          />
        </ActionForm>
        <p className="mt-3 text-xs text-zinc-500">
          ID <Mono>{serviceAccount.id}</Mono>. Created {formatDate(serviceAccount.created_at)}.
        </p>
      </Card>

      <Card title="Issue an API key">
        <ActionForm action={issueKey} submit="Issue key" pending="Issuing…" className="grid gap-4">
          {scope}
          <ScopeFields
            name="scopes"
            legend="Key scopes, within the account's ceiling"
            checked={serviceAccount.allowed_scopes}
            allowed={serviceAccount.allowed_scopes}
          />
          <Label className="w-40">
            Expires in days
            <Input name="expires_in_days" type="number" required min={1} max={90} defaultValue={30} />
          </Label>
        </ActionForm>
      </Card>

      <Card title="API keys">
        {keys.items.length === 0 ? (
          <p className="text-sm text-zinc-600">No keys issued yet.</p>
        ) : (
          <table className="w-full text-left text-sm">
            <thead className="text-zinc-500">
              <tr>
                <th className="py-2 font-medium">Key ID</th>
                <th className="py-2 font-medium">Scopes</th>
                <th className="py-2 font-medium">Expires</th>
                <th className="py-2 font-medium">State</th>
                <th className="py-2 font-medium">
                  <span className="sr-only">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-100">
              {keys.items.map((key) => {
                const state = keyState(key);
                return (
                  <tr key={key.id}>
                    <td className="py-2">
                      <Mono>{key.id}</Mono>
                    </td>
                    <td className="py-2">
                      <span className="flex flex-wrap gap-1">
                        {key.scopes.map((item) => (
                          <Badge key={item}>{item}</Badge>
                        ))}
                      </span>
                    </td>
                    <td className="py-2">{formatDate(key.expires_at)}</td>
                    <td className="py-2">{state}</td>
                    <td className="py-2 text-right">
                      {state === "active" ? (
                        <ActionForm
                          action={revokeKey}
                          submit="Revoke"
                          variant="danger"
                          pending="Revoking…"
                          confirm="Revoke this key? Clients using it stop working immediately."
                        >
                          {scope}
                          <input type="hidden" name="key_id" value={key.id} />
                        </ActionForm>
                      ) : null}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
        {after || keys.next_cursor ? (
          <nav className="mt-4 flex gap-4 text-sm">
            {after ? <Link href={base} className="underline">First page</Link> : null}
            {keys.next_cursor ? (
              <Link href={`${base}?after=${keys.next_cursor}`} className="underline">
                Next page
              </Link>
            ) : null}
          </nav>
        ) : null}
        <p className="mt-4 text-xs text-zinc-500">
          To rotate a key, issue a replacement, move the client to it, then revoke the old one.
        </p>
      </Card>
    </div>
  );
}
