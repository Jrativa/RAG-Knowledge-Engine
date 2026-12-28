import type { Metadata } from "next";
import Link from "next/link";

import { ActionForm } from "@/components/action-form";
import { Badge, Card, Input, Label, PageHeader, Select } from "@/components/ui";
import { api, expectOk } from "@/lib/api";
import { cursor } from "@/lib/validate";

import { createWorkspace } from "./actions";

export const metadata: Metadata = { title: "Workspaces" };

export default async function Workspaces({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const after = cursor((await searchParams).after);
  const page = await expectOk(
    await (await api()).GET("/v1/workspaces", {
      params: { query: { limit: 50, after } },
    }),
  );
  return (
    <>
      <PageHeader title="Workspaces" description="Workspaces you are a member of." />
      <div className="grid gap-6">
        <Card>
          {page.items.length === 0 ? (
            <p className="text-sm text-zinc-600">You are not a member of any workspace yet.</p>
          ) : (
            <ul className="divide-y divide-zinc-100">
              {page.items.map((workspace) => (
                <li key={workspace.id} className="flex items-center justify-between py-3">
                  <Link href={`/workspaces/${workspace.id}`} className="font-medium hover:underline">
                    {workspace.name}
                  </Link>
                  <span className="flex gap-2">
                    <Badge>{workspace.type}</Badge>
                    {workspace.status !== "active" ? <Badge>{workspace.status}</Badge> : null}
                  </span>
                </li>
              ))}
            </ul>
          )}
          {after || page.next_cursor ? (
            <nav className="mt-4 flex gap-4 text-sm">
              {after ? <Link href="/workspaces" className="underline">First page</Link> : null}
              {page.next_cursor ? (
                <Link href={`/workspaces?after=${page.next_cursor}`} className="underline">
                  Next page
                </Link>
              ) : null}
            </nav>
          ) : null}
        </Card>
        <Card title="Create a workspace">
          <ActionForm action={createWorkspace} submit="Create" pending="Creating…">
            <Label>
              Name
              <Input name="name" required maxLength={120} />
            </Label>
            <Label>
              Type
              <Select name="type" defaultValue="organization">
                <option value="organization">Organization</option>
                <option value="personal">Personal</option>
              </Select>
            </Label>
          </ActionForm>
        </Card>
      </div>
    </>
  );
}
